use crate::{
    Result,
    cli::Source,
    compose::Host,
    install_dir::{Stage, atomic_write, check_type, open_file, path_str},
    runner::{Mode, Output, Program},
    sha256::{digest, verify_sha256sums},
    state_machine::{StateMachine, UpdateState as S},
};
use std::{
    fs::File,
    io::{self, Read},
    path::{Path, PathBuf},
};
const RELEASE: &str = "https://github.com/Elemental-Development-Engineering/Slipcase/releases";
const MAX_TEXT: u64 = 4 * 1024 * 1024;

struct Release {
    compose: Vec<u8>,
    image: Option<PathBuf>,
}
fn read_asset(path: &Path) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    open_file(path)?
        .take(MAX_TEXT + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_TEXT {
        return Err("release text asset exceeds size limit".into());
    }
    Ok(bytes)
}
fn fetch(host: &Host<'_>, base: &str, file: &str) -> Result<Vec<u8>> {
    let url = format!("{base}/{file}");
    let response = host.call(
        Program::Curl,
        &[
            "-q",
            "--proto",
            "=https",
            "--tlsv1.2",
            "-fsSL",
            "--proto-redir",
            "=https",
            "--max-time",
            "60",
            "--max-filesize",
            "4194304",
            &url,
        ],
        Mode::Capture,
    )?;
    Ok(response.stdout.into_bytes())
}
fn prepare(host: &Host<'_>, source: &Source, stage: &Path) -> Result<Release> {
    let (manifest, compose, bundle) = match source {
        Source::Bundle(dir) => (
            read_asset(&dir.join("SHA256SUMS"))?,
            read_asset(&dir.join("compose.yaml"))?,
            Some(dir),
        ),
        _ => {
            let base = match source {
                Source::Tag(tag) => format!(
                    "{RELEASE}/download/v{}",
                    tag.strip_prefix('v').unwrap_or(tag)
                ),
                _ => format!("{RELEASE}/latest/download"),
            };
            (
                fetch(host, &base, "SHA256SUMS")?,
                fetch(host, &base, "compose.yaml")?,
                None,
            )
        }
    };
    let manifest =
        std::str::from_utf8(&manifest).map_err(|_| "invalid checksum manifest encoding")?;
    verify_sha256sums(manifest, "compose.yaml", &digest(&*compose)?)?;
    let image = if let Some(dir) = bundle {
        let name = if check_type(&dir.join("image.tar.gz"), false, false)? {
            "image.tar.gz"
        } else {
            "image.tar"
        };
        // Load the same private copy that was verified, even if the bundle changes.
        let staged = stage.join(name);
        let mut src = open_file(&dir.join(name))?;
        let mut dest = File::create_new(&staged)?;
        io::copy(&mut src, &mut dest)?;
        drop(dest);
        verify_sha256sums(manifest, name, &digest(File::open(&staged)?)?)?;
        Some(staged)
    } else {
        None
    };
    Ok(Release { compose, image })
}
pub(crate) fn update(host: &Host<'_>, source: &Source, no_backup: bool) -> Result<Output> {
    let mut machine = StateMachine::<S>::default();
    let result = perform(host, source, no_backup, &mut machine);
    if result.is_err() {
        machine.transition(S::Failed)?;
    }
    result
}
fn perform(
    host: &Host<'_>,
    source: &Source,
    no_backup: bool,
    machine: &mut StateMachine<S>,
) -> Result<Output> {
    host.preflight()?;
    let dir = &host.install.path;
    let compose = dir.join("compose.yaml");
    let previous = read_asset(&compose)?;
    let stage = Stage::new(dir)?;
    machine.transition(S::FetchVerifyRelease)?;
    let release = prepare(host, source, &stage.0)?;
    let mut backup = Output::default();
    if !no_backup {
        machine.transition(S::BackupCurrent)?;
        backup = host.backup(Some("pre-update"), false)?;
    }
    if let Err(mut failure) = activate(host, machine, &previous, release) {
        // Retain the backup path and digest even when image loading or startup fails.
        failure.stdout.insert_str(0, &backup.stdout);
        failure.stderr.insert_str(0, &backup.stderr);
        return Err(failure);
    }
    backup.stdout.push_str("Slipcase is ready.\n");
    Ok(backup)
}

fn activate(
    host: &Host<'_>,
    machine: &mut StateMachine<S>,
    previous: &[u8],
    release: Release,
) -> Result<()> {
    let dir = &host.install.path;
    let compose = dir.join("compose.yaml");
    machine.transition(S::SwapCompose)?;
    // A retry after a failed restart must retain the original recovery pin.
    if previous != release.compose {
        atomic_write(&dir.join("compose.yaml.before-update"), previous)?;
        atomic_write(&compose, &release.compose)?;
    }
    machine.transition(S::PullOrLoadImage)?;
    let (pull_policy, image) = if let Some(path) = release.image {
        ("never", host.docker(&["load", "-i", path_str(&path)?]))
    } else {
        ("missing", host.compose(&["pull", "slipcase"]))
    };
    if let Err(mut failure) = image {
        if let Err(e) = atomic_write(&compose, previous) {
            failure
                .stderr
                .push_str(&format!("could not reinstate previous compose.yaml: {e}\n"));
        }
        return Err(failure);
    }
    machine.transition(S::Restart)?;
    host.compose(&["up", "-d", "--pull", pull_policy, "slipcase"])?;
    host.probe("ready")?;
    machine.transition(S::Ready)?;
    Ok(())
}
