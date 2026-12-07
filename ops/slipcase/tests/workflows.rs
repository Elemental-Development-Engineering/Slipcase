use slipcase_host::{
    Env,
    json::{JsonValue, parse},
    run,
    runner::{Call, FakeRunner, Mode, Output},
};
use std::{
    fs,
    os::unix::fs::{PermissionsExt, symlink},
    path::PathBuf,
    sync::atomic::{AtomicUsize, Ordering},
};

#[path = "workflows/restore.rs"]
mod restore;
#[path = "workflows/uninstall.rs"]
mod uninstall;
#[path = "workflows/update.rs"]
mod update;

const RUNNING: &str = r#"{"Service":"slipcase","State":"running","Name":"library"}"#;
const DOWN: &str = r#"[{"Service":"slipcase","State":"exited","Name":"library"}]"#;
const PS: &[&str] = &["ps", "--format", "json", "--all", "slipcase"];
const EXEC: &[&str] = &["exec", "-T", "slipcase", "slipcase-admin"];
const OFFLINE: &[&str] = &["run", "--rm", "--no-deps", "slipcase", "slipcase-admin"];
const ENVFILE: &str = "COMPOSE_PROJECT_NAME='library'\nSLIPCASE_HTTP_PORT=8090\n";
const BASE: &str = include_str!("../../../compose.yaml");
fn ok(s: &str) -> Output {
    Output::ok(s)
}

struct Install {
    root: PathBuf,
    dir: PathBuf,
    env: Env,
}
impl Install {
    fn new() -> Self {
        static ID: AtomicUsize = AtomicUsize::new(0);
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("target")
            .join(format!(
                "test install {}-{}",
                std::process::id(),
                ID.fetch_add(1, Ordering::Relaxed)
            ));
        fs::create_dir(&root).unwrap();
        let dir = root.join("slipcase");
        fs::create_dir(&dir).unwrap();
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o700)).unwrap();
        for name in ["data", "backups"] {
            fs::create_dir(dir.join(name)).unwrap();
        }
        fs::write(dir.join("compose.yaml"), BASE).unwrap();
        fs::write(dir.join(".env"), ENVFILE).unwrap();
        Self {
            env: Env {
                home: Some(root.clone()),
                docker_host: Some("unix:///local.sock".into()),
                docker_context: None,
            },
            root,
            dir,
        }
    }
    fn run(&self, args: &[&str], runner: &FakeRunner) -> Output {
        run(args.iter().copied(), runner, &self.env)
    }
    // The first external command checks the install identity, like install.sh.
    fn script(&self, args: &[&str], replies: Vec<Output>) -> (Output, Vec<Call>) {
        let runner = FakeRunner::new(std::iter::once(ok("")).chain(replies));
        let out = self.run(args, &runner);
        assert_eq!(runner.remaining(), 0, "{}", out.stderr);
        let mut calls = runner.calls();
        assert_eq!(
            calls.remove(0).args,
            [
                "ps",
                "-a",
                "--filter",
                "label=com.docker.compose.project=library",
                "--format",
                r#"{{.Label "com.docker.compose.project.working_dir"}}"#
            ]
        );
        (out, calls)
    }
    fn args<'a>(&self, call: &'a Call) -> &'a [String] {
        assert_eq!(call.cwd, self.dir);
        let mut prefix = vec![
            "compose".into(),
            "-p".into(),
            "library".into(),
            "--project-directory".into(),
            self.dir.display().to_string(),
            "-f".into(),
            self.dir.join("compose.yaml").display().to_string(),
        ];
        if self.dir.join("compose.override.yaml").exists() {
            prefix.extend([
                "-f".into(),
                self.dir.join("compose.override.yaml").display().to_string(),
            ]);
        }
        call.args
            .strip_prefix(prefix.as_slice())
            .expect("pinned Compose invocation")
    }
}
impl Drop for Install {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.root).unwrap();
    }
}
fn success(o: &Output) {
    assert_eq!(o.code, 0, "{}", o.stderr);
}

#[test]
fn status_checks_both_sources_and_preserves_unreadable() {
    for (ps, running, record) in [
        (RUNNING, true, "completed"),
        (DOWN, false, "unreadable"),
        ("", false, "none"),
    ] {
        let i = Install::new();
        let (out, c) = i.script(
            &["status", "--json"],
            vec![ok(ps), ok(&format!(r#"{{"state":"{record}","extra":42}}"#))],
        );
        success(&out);
        assert_eq!(c.len(), 2);
        assert_eq!(i.args(&c[0]), PS);
        let view = parse(&out.stdout).unwrap();
        assert_eq!(view.get("running"), Some(&JsonValue::Bool(running)));
        assert_eq!(
            view.get("restore").unwrap().get("state").unwrap().as_str(),
            Some(record)
        );
        assert_eq!(
            view.get("restore")
                .unwrap()
                .get("extra")
                .unwrap()
                .to_string(),
            "42"
        );
        assert_eq!(
            i.args(&c[1]),
            [
                if running { EXEC } else { OFFLINE },
                &["restore", "--status", "--json"]
            ]
            .concat()
        );
    }
}
#[test]
fn malformed_ps_aborts_before_admin_or_mutation() {
    let i = Install::new();
    for invalid in ["not JSON", r#"{"Service":"slipcase"}"#] {
        let (out, c) = i.script(&["restore", "test.zip"], vec![ok(invalid)]);
        assert_ne!(out.code, 0);
        assert_eq!(c.len(), 1);
    }
}
#[test]
fn lifecycle_and_streaming_logs_pin_files_and_project() {
    let i = Install::new();
    fs::write(i.dir.join("compose.override.yaml"), "services: {}\n").unwrap();
    for (args, expected, mode) in [
        (&["start"][..], &["up", "-d", "slipcase"][..], Mode::Capture),
        (&["stop"], &["stop", "slipcase"], Mode::Capture),
        (&["restart"], &["restart", "slipcase"], Mode::Capture),
        (
            &["logs", "--follow", "--tail", "0"],
            &["logs", "--follow", "--tail", "0", "slipcase"],
            Mode::Stream,
        ),
    ] {
        let (out, c) = i.script(args, vec![ok("")]);
        success(&out);
        assert_eq!(c.len(), 1);
        assert_eq!(i.args(&c[0]), expected);
        assert_eq!(c[0].mode, mode);
    }
}
#[test]
fn backup_preserves_running_and_offline_admin_output() {
    let i = Install::new();
    let report = "{\"kept\":\"pre-update\",\"op\":null,\"existing\":false}\n";
    for (ps, entry) in [(RUNNING, EXEC), (DOWN, OFFLINE)] {
        let (o, c) = i.script(
            &["backup", "--keep", "pre-update", "--json"],
            vec![ok(ps), ok(report)],
        );
        success(&o);
        assert_eq!(o.stdout, report);
        assert_eq!(
            i.args(&c[1]),
            [entry, &["backup", "--keep", "pre-update", "--json"]].concat()
        );
    }
}
#[test]
fn setup_link_uses_current_boot_real_port_tls_and_only_prints_link() {
    let i = Install::new();
    let logs=Output{stdout:"a private log line\n".into(),stderr:"SLIPCASE SETUP CODE: AAAA-BBBB-CCCC\n==== SLIPCASE SETUP CODE: A222-B333-C444 ==== claim\n".into(),code:0};
    let (o, c) = i.script(
        &["setup-link"],
        vec![
            ok("abc123\n"),
            ok("2026-12-01T00:00:00Z\n"),
            ok("https\n"),
            ok("[::]:8090\n"),
            logs,
        ],
    );
    success(&o);
    assert_eq!(o.stdout, "https://[::1]:8090/setup#code=A222-B333-C444\n");
    assert_eq!(o.stderr, "");
    assert_eq!(
        c[1].args,
        ["inspect", "--format", "{{.State.StartedAt}}", "abc123"]
    );
    assert_eq!(
        i.args(&c[4]),
        [
            "logs",
            "--no-color",
            "--no-log-prefix",
            "--since",
            "2026-12-01T00:00:00Z",
            "slipcase"
        ]
    );
}
#[test]
fn setup_link_suppresses_claimed_code_and_log_errors() {
    let i = Install::new();
    let (o, c) = i.script(&["setup-link"], vec![ok("abc"), ok("now"), ok("claimed")]);
    assert_ne!(o.code, 0);
    assert_eq!(c.len(), 3);
    let (o, _) = i.script(
        &["setup-link"],
        vec![
            ok("abc"),
            ok("now"),
            ok("http"),
            ok("0.0.0.0:8080"),
            Output::error(7, "private log data"),
        ],
    );
    assert_eq!(o.code, 7);
    assert!(o.stdout.is_empty());
    assert!(!o.stderr.contains("private"));
}
#[test]
fn doctor_enforces_version_and_preserves_admin_fail_checks() {
    let i = Install::new();
    for v in ["2.23.9", "invalid", "2.24", "2.z.0"] {
        let (o, c) = i.script(&["doctor", "--json"], vec![ok("Linux"), ok(v)]);
        assert_eq!(o.code, 1);
        assert!(o.stdout.contains("\"status\":\"fail\""));
        assert_eq!(c.len(), 2);
    }
    let report = "[{\"name\":\"database\",\"status\":\"fail\",\"message\":\"missing\"}]\n";
    let (o, c) = i.script(
        &["doctor", "--json"],
        vec![
            ok("Linux"),
            ok("v2.24.0-desktop.2\n"),
            ok(RUNNING),
            Output {
                code: 1,
                ..ok(report)
            },
        ],
    );
    assert_eq!(o.code, 1);
    assert_eq!(o.stdout, report);
    assert_eq!(i.args(&c[3]), [EXEC, &["doctor", "--json"]].concat());
    let (o, _) = i.script(
        &["doctor"],
        vec![ok("Linux"), ok("3.0.1"), ok(DOWN), ok("[ OK ] check")],
    );
    success(&o);
}
#[test]
fn doctor_permissions_and_symlink_safety() {
    let i = Install::new();
    let runner = FakeRunner::default();
    fs::set_permissions(&i.dir, fs::Permissions::from_mode(0o777)).unwrap();
    let o = i.run(&["doctor", "--json"], &runner);
    assert_eq!(o.code, 1);
    assert!(o.stdout.contains("install directory"));
    fs::set_permissions(&i.dir, fs::Permissions::from_mode(0o700)).unwrap();
    fs::remove_file(i.dir.join(".env")).unwrap();
    symlink("missing", i.dir.join(".env")).unwrap();
    assert_eq!(i.run(&["doctor"], &runner).code, 1);
    assert!(runner.calls().is_empty());
}
#[test]
fn strict_parser_help_version_and_agent_guidance_are_offline() {
    let i = Install::new();
    let f = FakeRunner::default();
    for args in [
        &["bogus"][..],
        &["start", "--json"],
        &["--dir"],
        &["status", "--json", "--json"],
        &["backup", "--keep", "Bad"],
        &["update", "--version", "v"],
        &["update", "--bundle", "dir", "--version", "v2"],
        &["logs", "--tail", "-1"],
        &["restore"],
        &["restore", "../test.zip"],
        &["restore", "test.zip", "--expect-sha256", "123"],
    ] {
        assert_eq!(i.run(args, &f).code, 2, "{args:?}");
    }
    assert!(i.run(&["--help"], &f).stdout.contains("uninstall"));
    assert_eq!(i.run(&["--version"], &f).stdout, "slipcase 1.0.0-rc.3\n");
    let o = i.run(&["agent-help"], &f);
    success(&o);
    for text in [
        "Settings → Agents",
        "isolated",
        "read-only token",
        "docs/agent-guide.md",
    ] {
        assert!(o.stdout.contains(text));
    }
    assert!(!o.stdout.contains("sudo"));
    assert!(f.calls().is_empty());
}
#[test]
fn remote_daemon_project_collision_and_concurrent_change_fail_closed() {
    let mut i = Install::new();
    i.env.docker_host = Some("ssh://garage".into());
    let f = FakeRunner::default();
    assert_ne!(i.run(&["start"], &f).code, 0);
    assert!(f.calls().is_empty());
    i.env.docker_context = Some("local-override".into());
    let f = FakeRunner::new([ok("unix:///sock"), ok("/another/install")]);
    assert_ne!(i.run(&["stop"], &f).code, 0);
    assert_eq!(f.calls().len(), 2);
    let lock = fs::File::open(&i.dir).unwrap();
    lock.try_lock().unwrap();
    assert!(i.run(&["restart"], &f).stderr.contains("lock"));
    assert_eq!(f.calls().len(), 2);
}

#[test]
fn status_reports_missing_install_as_json_and_rejects_unsettled_restore() {
    let i = Install::new();
    let f = FakeRunner::default();
    let missing = i.root.join("missing");
    let o = i.run(
        &["status", "--dir", missing.to_str().unwrap(), "--json"],
        &f,
    );
    assert_ne!(o.code, 0);
    assert!(parse(&o.stdout).unwrap().get("error").is_some());
    assert!(f.calls().is_empty());
    let (o, c) = i.script(
        &["restore", "test.zip"],
        vec![ok(r#"{"Service":"slipcase","State":"restarting"}"#)],
    );
    assert_ne!(o.code, 0);
    assert_eq!(c.len(), 1);
}
