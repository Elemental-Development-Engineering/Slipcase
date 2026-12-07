pub mod cli;
mod compose;
pub mod install_dir;
pub mod json;
mod restore;
pub mod runner;
pub mod sha256;
pub mod state_machine;
mod uninstall;
mod update;

use cli::Command;
use compose::Host;
use install_dir::InstallDir;
use runner::{CommandRunner, Output};
use std::{env, fs::File, io, path::PathBuf};

pub struct Env {
    pub home: Option<PathBuf>,
    pub docker_host: Option<String>,
    pub docker_context: Option<String>,
}
impl Env {
    pub fn host() -> Self {
        Self {
            home: env::var_os("HOME").map(PathBuf::from),
            docker_host: env::var("DOCKER_HOST").ok(),
            docker_context: env::var("DOCKER_CONTEXT").ok(),
        }
    }
}
type Result<T> = std::result::Result<T, Output>;
impl From<String> for Output {
    fn from(s: String) -> Self {
        Self::error(1, s)
    }
}
impl From<&str> for Output {
    fn from(s: &str) -> Self {
        Self::error(1, s)
    }
}
impl From<io::Error> for Output {
    fn from(e: io::Error) -> Self {
        Self::error(1, e.to_string())
    }
}
impl<S: state_machine::State> From<state_machine::TransitionError<S>> for Output {
    fn from(e: state_machine::TransitionError<S>) -> Self {
        Self::error(1, e.to_string())
    }
}

const AGENT_HELP: &str = "In Settings → Agents, enable MCP and create a read-only token.
Copy its configuration into your isolated agent runtime and keep the secret there.
https://github.com/Elemental-Development-Engineering/Slipcase/blob/HEAD/docs/agent-guide.md
";

/// Arguments exclude argv[0]. Captured commands return their streams separately;
/// live logs inherit the terminal. Admin output and exit status survive orchestration.
pub fn run(
    args: impl IntoIterator<Item = impl Into<String>>,
    runner: &dyn CommandRunner,
    env: &Env,
) -> Output {
    let cli = match cli::parse(args.into_iter().map(Into::into)) {
        Ok(cli) => cli,
        Err(e) => return Output::error(2, e),
    };
    match cli.command {
        Command::Help => return Output::ok(cli::HELP),
        Command::Version => {
            return Output::ok(concat!("slipcase ", env!("CARGO_PKG_VERSION"), "\n"));
        }
        Command::AgentHelp => return Output::ok(AGENT_HELP),
        _ => {}
    }
    let result = dispatch(&cli, runner, env);
    match result {
        Err(mut e)
            if matches!(cli.command, Command::Doctor { json: true }) && e.stdout.is_empty() =>
        {
            let message = json::JsonValue::String(e.stderr.trim().into());
            e.stdout =
                format!("[{{\"name\":\"host\",\"status\":\"fail\",\"message\":{message}}}]\n");
            e
        }
        Err(mut e) if matches!(cli.command, Command::Status { json: true }) => {
            let message = json::JsonValue::String(e.stderr.trim().into());
            e.stdout = format!("{{\"error\":{message},\"exit_code\":{}}}\n", e.code);
            e
        }
        Ok(o) | Err(o) => o,
    }
}
fn dispatch(cli: &cli::Cli, runner: &dyn CommandRunner, env: &Env) -> Result<Output> {
    let dir = cli
        .dir
        .clone()
        .or_else(|| env.home.as_ref().map(|p| p.join("slipcase")))
        .ok_or("HOME or --dir is required")?;
    let install = InstallDir::open(&dir)?;
    let host = Host {
        install,
        runner,
        env,
    };
    // Advisory lock on the directory inode avoids stale lockfiles after interruption.
    let _lock = match cli.command {
        Command::Start
        | Command::Stop
        | Command::Restart
        | Command::Backup { .. }
        | Command::Restore(_)
        | Command::Update { .. }
        | Command::Uninstall { .. } => {
            let lock = File::open(&host.install.path)?;
            lock.try_lock()
                .map_err(|e| format!("cannot lock install directory: {e}"))?;
            Some(lock)
        }
        _ => None,
    };
    use Command::*;
    match &cli.command {
        Restore(opts) => restore::restore(&host, opts),
        Update { source, no_backup } => update::update(&host, source, *no_backup),
        Uninstall { delete_data, yes } => uninstall::uninstall(&host, *delete_data, *yes),
        _ => {
            host.preflight()?;
            match &cli.command {
                Status { json } => host.status(*json),
                Start => host.compose(&["up", "-d", "slipcase"]),
                Stop => host.compose(&["stop", "slipcase"]),
                Restart => host.compose(&["restart", "slipcase"]),
                Logs { follow, tail } => host.logs(*follow, *tail),
                SetupLink => host.setup_link(),
                Backup { keep, json } => host.backup(keep.as_deref(), *json),
                Doctor { json } => host.doctor(*json),
                _ => unreachable!(),
            }
        }
    }
}
