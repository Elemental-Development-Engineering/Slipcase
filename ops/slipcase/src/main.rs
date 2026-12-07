use slipcase_host::{Env, run, runner::RealRunner};
use std::{
    io::{self, Write},
    process::ExitCode,
};

fn main() -> ExitCode {
    let args: Result<Vec<_>, _> = std::env::args_os()
        .skip(1)
        .map(|s| s.into_string())
        .collect();
    let Ok(args) = args else {
        eprintln!("slipcase: arguments must be UTF-8");
        return 2.into();
    };
    let result = run(args, &RealRunner, &Env::host());
    let _ = io::stderr().lock().write_all(result.stderr.as_bytes());
    if io::stdout()
        .lock()
        .write_all(result.stdout.as_bytes())
        .is_err()
    {
        return ExitCode::FAILURE;
    }
    result.code.into()
}
