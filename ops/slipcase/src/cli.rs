use crate::install_dir::{archive_path, valid_kind, valid_sha256, valid_tag};
use std::{collections::BTreeSet, path::PathBuf};

pub const HELP: &str = "Usage: slipcase [--dir PATH] COMMAND [OPTIONS]
  status [--json]
  start | stop | restart
  logs [--follow] [--tail N]
  setup-link
  backup [--keep KIND] [--json]
  restore ARCHIVE [--verify-only] [--force] [--no-migrate] [--expect-sha256 HEX] [--json]
  update [--version TAG | --bundle DIR] [--no-backup]
  doctor [--json]
  agent-help
  uninstall [--delete-data] --yes

The install directory defaults to $HOME/slipcase. Give restore a backup filename
or a path under /backups or /data/backups inside the container.
Uninstall removes the Compose containers and network. --delete-data also removes
project volumes and data/, and empties backups/. Only the catalog pointer may be a symlink.
Use --help for usage or --version for the host CLI version.
";
#[derive(Debug, Default)]
pub struct Restore {
    pub archive: String,
    pub verify_only: bool,
    pub force: bool,
    pub no_migrate: bool,
    pub sha: Option<String>,
    pub json: bool,
}
#[derive(Debug)]
pub enum Source {
    Latest,
    Tag(String),
    Bundle(PathBuf),
}
#[derive(Debug)]
pub enum Command {
    Help,
    Version,
    Status { json: bool },
    Start,
    Stop,
    Restart,
    Logs { follow: bool, tail: Option<u64> },
    SetupLink,
    Backup { keep: Option<String>, json: bool },
    Restore(Restore),
    Update { source: Source, no_backup: bool },
    Doctor { json: bool },
    AgentHelp,
    Uninstall { delete_data: bool, yes: bool },
}
pub struct Cli {
    pub dir: Option<PathBuf>,
    pub command: Command,
}
pub fn parse(args: impl IntoIterator<Item = String>) -> Result<Cli, String> {
    let mut args = args.into_iter();
    let mut dir = None;
    let mut command = None;
    let mut seen = BTreeSet::new();
    while let Some(token) = args.next() {
        let arg = token.as_str();
        if arg.starts_with("--") && !seen.insert(token.clone()) {
            return Err(format!("duplicate option {arg}"));
        }
        let mut value = || {
            args.next()
                .filter(|s| !s.is_empty() && !s.starts_with('-'))
                .ok_or_else(|| format!("{arg} needs a value"))
        };
        use Command::*;
        match (command.as_mut(), arg) {
            (_, "--dir") => dir = Some(PathBuf::from(value()?)),
            (None, "--help") => command = Some(Help),
            (None, "--version") => command = Some(Version),
            (None, "status") => command = Some(Status { json: false }),
            (None, "start") => command = Some(Start),
            (None, "stop") => command = Some(Stop),
            (None, "restart") => command = Some(Restart),
            (None, "logs") => {
                command = Some(Logs {
                    follow: false,
                    tail: None,
                })
            }
            (None, "setup-link") => command = Some(SetupLink),
            (None, "backup") => {
                command = Some(Backup {
                    keep: None,
                    json: false,
                })
            }
            (None, "restore") => command = Some(Restore(Default::default())),
            (None, "update") => {
                command = Some(Update {
                    source: Source::Latest,
                    no_backup: false,
                })
            }
            (None, "doctor") => command = Some(Doctor { json: false }),
            (None, "agent-help") => command = Some(AgentHelp),
            (None, "uninstall") => {
                command = Some(Uninstall {
                    delete_data: false,
                    yes: false,
                })
            }
            (Some(Status { json } | Backup { json, .. } | Doctor { json }), "--json") => {
                *json = true
            }
            (Some(Logs { follow, .. }), "--follow") => *follow = true,
            (Some(Logs { tail, .. }), "--tail") => {
                let n = value()?;
                *tail = Some(
                    n.parse()
                        .ok()
                        .filter(|_: &u64| n.bytes().all(|b| b.is_ascii_digit()))
                        .ok_or("invalid --tail count")?,
                );
            }
            (Some(Backup { keep, .. }), "--keep") => {
                let k = value()?;
                if !valid_kind(&k) {
                    return Err("invalid --keep kind".into());
                }
                *keep = Some(k);
            }
            (Some(Restore(r)), "--json") => r.json = true,
            (Some(Restore(r)), "--force") => r.force = true,
            (Some(Restore(r)), "--verify-only") => r.verify_only = true,
            (Some(Restore(r)), "--no-migrate") => r.no_migrate = true,
            (Some(Restore(r)), "--expect-sha256") => {
                let h = value()?;
                if !valid_sha256(&h) {
                    return Err("expected 64 SHA-256 hex digits".into());
                }
                r.sha = Some(h);
            }
            (Some(Restore(r)), name) if !name.starts_with('-') && r.archive.is_empty() => {
                r.archive = archive_path(name)?
            }
            (Some(Update { source, .. }), "--version" | "--bundle") => {
                if !matches!(source, Source::Latest) {
                    return Err("choose either --version or --bundle".into());
                }
                let s = value()?;
                *source = if arg == "--bundle" {
                    Source::Bundle(s.into())
                } else if valid_tag(&s) {
                    Source::Tag(s)
                } else {
                    return Err("invalid release tag".into());
                };
            }
            (Some(Update { no_backup, .. }), "--no-backup") => *no_backup = true,
            (Some(Uninstall { delete_data, .. }), "--delete-data") => *delete_data = true,
            (Some(Uninstall { yes, .. }), "--yes") => *yes = true,
            (Some(_), "--help") => command = Some(Help),
            _ => return Err(format!("unexpected argument {arg} (see --help)")),
        }
    }
    let command = command.ok_or("missing command (see --help)")?;
    if matches!(&command, Command::Restore(r) if r.archive.is_empty()) {
        return Err("restore needs ARCHIVE".into());
    }
    Ok(Cli { dir, command })
}
