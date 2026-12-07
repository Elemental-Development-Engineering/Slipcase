use super::*;
const REFUSAL: &str = "{\"result\":\"refused\",\"touched\":false,\"code\":\"hash_mismatch\",\"reason\":\"checksum\",\"verified\":false,\"op\":null}\n";
#[test]
fn swaps_offline_then_starts_and_preserves_report() {
    let i = Install::new();
    let sha = "a1".repeat(32);
    let report = "{\"result\":\"completed\",\"verified\":true,\"touched\":true}\n";
    let (o, c) = i.script(
        &[
            "restore",
            "test.zip",
            "--force",
            "--no-migrate",
            "--expect-sha256",
            &sha,
            "--json",
        ],
        vec![ok(RUNNING), ok("stopping"), ok(report), ok("starting")],
    );
    success(&o);
    assert_eq!(o.stdout, report);
    assert_eq!(c.len(), 4);
    assert_eq!(i.args(&c[1]), ["stop", "slipcase"]);
    assert_eq!(
        i.args(&c[2]),
        [
            OFFLINE,
            &[
                "restore",
                "/backups/test.zip",
                "--force",
                "--no-migrate",
                "--expect-sha256",
                &sha,
                "--json"
            ]
        ]
        .concat()
    );
    assert_eq!(i.args(&c[3]), ["up", "-d", "slipcase"]);
}
#[test]
fn verify_only_never_stops_or_starts() {
    let i = Install::new();
    for ps in [RUNNING, DOWN] {
        let (o, c) = i.script(
            &[
                "restore",
                "/data/backups/test.zip",
                "--verify-only",
                "--json",
            ],
            vec![ok(ps), ok("{\"result\":\"verified\"}\n")],
        );
        success(&o);
        assert_eq!(c.len(), 2);
        let command = i.args(&c[1]);
        let tail = [
            "restore",
            "/data/backups/test.zip",
            "--verify-only",
            "--json",
        ];
        if ps == RUNNING {
            assert_eq!(&command[..5], ["exec", "-T", "slipcase", "python", "-c"]);
            assert!(command[5].contains("TemporaryDirectory"));
            assert!(command[5].contains(r#""--data-dir", scratch"#));
            assert_eq!(command[6], "slipcase-admin");
            assert_eq!(command[7..], tail);
        } else {
            assert_eq!(command, [OFFLINE, &tail].concat());
        }
    }
}
#[test]
fn refusal_restarts_only_a_previously_running_server() {
    let i = Install::new();
    for (ps, running) in [(RUNNING, true), (DOWN, false)] {
        let mut replies = vec![ok(ps)];
        if running {
            replies.push(ok(""));
        }
        replies.push(Output {
            code: 76,
            stdout: REFUSAL.into(),
            stderr: "error: checksum\n".into(),
        });
        if running {
            replies.push(ok("starting"));
        }
        let (o, c) = i.script(&["restore", "test.zip", "--json"], replies);
        assert_eq!(o.code, 76);
        assert_eq!(o.stdout, REFUSAL);
        assert_eq!(o.stderr, "error: checksum\n");
        assert_eq!(c.len(), if running { 4 } else { 2 });
        if running {
            assert_eq!(i.args(&c[3]), ["up", "-d", "slipcase"]);
        }
    }
}
#[test]
fn lock_conflict_or_incomplete_swap_never_restarts() {
    let i = Install::new();
    for (code, result) in [(75, "catalog_in_use"), (77, "incomplete")] {
        let (o, c) = i.script(
            &["restore", "test.zip", "--json"],
            vec![
                ok(RUNNING),
                ok(""),
                Output {
                    code,
                    stdout: format!("{{\"result\":\"{result}\"}}\n"),
                    stderr: "error\n".into(),
                },
            ],
        );
        assert_eq!(o.code, code);
        assert!(o.stdout.contains(result));
        assert_eq!(o.stderr, "error\n");
        assert_eq!(c.len(), 3);
    }
}
#[test]
fn failed_recovery_still_reports_original_refusal() {
    let i = Install::new();
    let (o, _) = i.script(
        &["restore", "test.zip", "--json"],
        vec![
            ok(RUNNING),
            ok(""),
            Output {
                code: 76,
                ..ok(REFUSAL)
            },
            Output::error(1, "cannot start"),
        ],
    );
    assert_eq!(o.code, 76);
    assert_eq!(o.stdout, REFUSAL);
    assert!(o.stderr.contains("cannot start"));
}
