use super::*;
use slipcase_host::{runner::Program, sha256::digest};
const NEW: &str = "services:\n  slipcase:\n    image: example/slipcase:2\n";
fn manifest() -> String {
    format!("{} *./compose.yaml\n", digest(NEW.as_bytes()).unwrap())
}

#[test]
fn github_tag_backup_swap_pull_and_readiness() {
    let i = Install::new();
    fs::write(i.dir.join("compose.override.yaml"), "override\n").unwrap();
    for name in ["data/catalog", "backups/keep.zip"] {
        fs::write(i.dir.join(name), name).unwrap();
    }
    let (o, c) = i.script(
        &["update", "--version", "2.0.0"],
        vec![
            ok(&manifest()),
            ok(NEW),
            ok(RUNNING),
            ok("backup written\nsha256: abc\n"),
            ok(""),
            ok(""),
            ok(""),
        ],
    );
    success(&o);
    assert!(o.stdout.contains("sha256: abc"));
    assert_eq!(c.len(), 7);
    for (call, file) in c.iter().zip(["SHA256SUMS", "compose.yaml"]) {
        assert_eq!(call.program, Program::Curl);
        assert_eq!(
            call.args,
            [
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
                &format!(
                    "https://github.com/Elemental-Development-Engineering/Slipcase/releases/download/v2.0.0/{file}"
                )
            ]
        );
    }
    assert_eq!(i.args(&c[2]), PS);
    assert_eq!(
        i.args(&c[3]),
        [EXEC, &["backup", "--keep", "pre-update"]].concat()
    );
    assert_eq!(i.args(&c[4]), ["pull", "slipcase"]);
    assert_eq!(i.args(&c[5]), ["up", "-d", "--pull", "missing", "slipcase"]);
    let probe = i.args(&c[6]);
    assert_eq!(&probe[..5], ["exec", "-T", "slipcase", "python", "-c"]);
    assert!(probe[5].contains("/readyz"));
    assert_eq!(probe[6], "ready");
    for (path, expected) in [
        ("compose.yaml", NEW),
        ("compose.yaml.before-update", BASE),
        (".env", ENVFILE),
        ("compose.override.yaml", "override\n"),
        ("data/catalog", "data/catalog"),
        ("backups/keep.zip", "backups/keep.zip"),
    ] {
        assert_eq!(fs::read_to_string(i.dir.join(path)).unwrap(), expected);
    }
    assert_eq!(
        fs::metadata(i.dir.join("compose.yaml"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777,
        0o600
    );
}
#[test]
fn offline_bundle_verifies_tar_or_gzip_and_skips_backup_when_requested() {
    for name in ["image.tar", "image.tar.gz"] {
        let i = Install::new();
        let bundle = i.root.join("offline bundle");
        fs::create_dir(&bundle).unwrap();
        let image = b"fake fixture image";
        let hash = digest(&image[..]).unwrap();
        fs::write(bundle.join(name), image).unwrap();
        fs::write(bundle.join("compose.yaml"), NEW).unwrap();
        fs::write(
            bundle.join("SHA256SUMS"),
            format!("{}{hash}  {name}\n", manifest()),
        )
        .unwrap();
        let args = [
            "update",
            "--bundle",
            bundle.to_str().unwrap(),
            "--no-backup",
        ];
        let (o, c) = i.script(&args, vec![ok("loaded"), ok("up"), ok("")]);
        success(&o);
        assert_eq!(c.len(), 3);
        assert_eq!(c[0].program, Program::Docker);
        assert_eq!(c[0].args[..2], ["load", "-i"]);
        let staged = PathBuf::from(&c[0].args[2]);
        assert!(staged.starts_with(&i.dir));
        assert!(staged.ends_with(name));
        assert!(!staged.exists());
        assert_eq!(i.args(&c[1]), ["up", "-d", "--pull", "never", "slipcase"]);
        assert_eq!(fs::read_to_string(i.dir.join("compose.yaml")).unwrap(), NEW);
    }
}
#[test]
fn checksum_mismatches_abort_before_backup_swap_or_load() {
    let i = Install::new();
    let (o, c) = i.script(&["update"], vec![ok(&manifest()), ok("tampered")]);
    assert_ne!(o.code, 0);
    assert!(o.stderr.contains("checksum mismatch"));
    assert_eq!(c.len(), 2);
    assert!(c[0].args.last().unwrap().contains("/latest/download/"));
    let bundle = i.root.join("bundle");
    fs::create_dir(&bundle).unwrap();
    fs::write(bundle.join("compose.yaml"), NEW).unwrap();
    fs::write(bundle.join("image.tar"), "damaged").unwrap();
    fs::write(
        bundle.join("SHA256SUMS"),
        format!("{}{}  image.tar\n", manifest(), "a".repeat(64)),
    )
    .unwrap();
    let (o, c) = i.script(&["update", "--bundle", bundle.to_str().unwrap()], vec![]);
    assert_ne!(o.code, 0);
    assert!(o.stderr.contains("checksum mismatch for image.tar"));
    assert!(c.is_empty());
    assert_eq!(
        fs::read_to_string(i.dir.join("compose.yaml")).unwrap(),
        BASE
    );
    assert!(!i.dir.join("compose.yaml.before-update").exists());
}
#[test]
fn failed_backup_leaves_compose_untouched_and_failed_pull_reinstates_it() {
    let i = Install::new();
    let (o, c) = i.script(
        &["update"],
        vec![
            ok(&manifest()),
            ok(NEW),
            ok(DOWN),
            Output::error(12, "disk full"),
        ],
    );
    assert_eq!(o.code, 12);
    assert_eq!(c.len(), 4);
    assert_eq!(
        i.args(&c[3]),
        [OFFLINE, &["backup", "--keep", "pre-update"]].concat()
    );
    assert_eq!(
        fs::read_to_string(i.dir.join("compose.yaml")).unwrap(),
        BASE
    );
    assert!(!i.dir.join("compose.yaml.before-update").exists());
    let (o, c) = i.script(
        &["update", "--no-backup"],
        vec![ok(&manifest()), ok(NEW), Output::error(3, "pull failed")],
    );
    assert_eq!(o.code, 3);
    assert_eq!(c.len(), 3);
    assert_eq!(
        fs::read_to_string(i.dir.join("compose.yaml")).unwrap(),
        BASE
    );
}
#[test]
fn failed_readiness_preserves_recovery_compose() {
    let i = Install::new();
    let (o, _) = i.script(
        &["update", "--no-backup"],
        vec![
            ok(&manifest()),
            ok(NEW),
            ok(""),
            ok(""),
            Output::error(9, "not ready"),
        ],
    );
    assert_eq!(o.code, 9);
    assert!(!o.stdout.contains("ready"));
    assert_eq!(
        fs::read_to_string(i.dir.join("compose.yaml.before-update")).unwrap(),
        BASE
    );
}
