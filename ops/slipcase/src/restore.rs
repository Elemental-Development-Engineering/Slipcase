use crate::{
    Result,
    cli::Restore,
    compose::Host,
    runner::Output,
    state_machine::{RestoreState as S, StateMachine},
};

pub(crate) fn restore(host: &Host<'_>, opts: &Restore) -> Result<Output> {
    let mut machine = StateMachine::<S>::default();
    let result = perform(host, opts, &mut machine);
    if result.is_err() && machine.state() != S::Refused {
        machine.transition(S::Failed)?;
    }
    result
}
fn perform(host: &Host<'_>, opts: &Restore, machine: &mut StateMachine<S>) -> Result<Output> {
    host.preflight()?;
    let running = host.running()?;
    let mut args = vec!["restore", &opts.archive];
    if opts.verify_only {
        args.push("--verify-only");
    }
    if opts.force {
        args.push("--force");
    }
    if opts.no_migrate {
        args.push("--no-migrate");
    }
    if let Some(sha) = opts.sha.as_deref() {
        args.extend(["--expect-sha256", sha]);
    }
    if opts.json {
        args.push("--json");
    }
    if opts.verify_only {
        machine.transition(S::VerifyOnly)?;
    } else {
        machine.transition(S::StopServer)?;
        if running {
            host.compose(&["stop", "slipcase"])?;
        }
        machine.transition(S::ApplyAtomicSwap)?;
    }
    let outcome = if opts.verify_only && running {
        let mut command = vec![
            "exec",
            "-T",
            "slipcase",
            "python",
            "-c",
            VERIFY_ONLINE,
            "slipcase-admin",
        ];
        command.extend(args);
        host.compose(&command)
    } else {
        host.admin(false, &args)
    };
    match outcome {
        Ok(mut report) => {
            if !opts.verify_only {
                machine.transition(S::StartServer)?;
                if let Err(start) = host.compose(&["up", "-d", "slipcase"]) {
                    report.code = start.code;
                    report
                        .stderr
                        .push_str("restore completed but the server could not start\n");
                    report.stderr.push_str(&start.stderr);
                    return Err(report);
                }
            }
            machine.transition(S::Completed)?;
            Ok(report)
        }
        Err(mut refusal) if refusal.code == 76 => {
            if running && !opts.verify_only {
                machine.transition(S::StartServer)?;
                if let Err(start) = host.compose(&["up", "-d", "slipcase"]) {
                    refusal
                        .stderr
                        .push_str("restore refused; restarting the original server failed\n");
                    refusal.stderr.push_str(&start.stderr);
                    return Err(refusal);
                }
            }
            machine.transition(S::Refused)?;
            Err(refusal)
        }
        Err(error) => Err(error),
    }
}

// The admin takes a catalog lock even when verifying. Keep its working copy on the
// data filesystem (the container's /tmp is a capped tmpfs) and remove it on exit.
const VERIFY_ONLINE: &str = r#"import os, subprocess, sys, tempfile
with tempfile.TemporaryDirectory(prefix=".verify-", dir=os.getenv("DATA_DIR") or "/data") as scratch:
    result = subprocess.run([*sys.argv[1:], "--data-dir", scratch])
sys.exit(result.returncode if result.returncode >= 0 else 128 - result.returncode)
"#;
