use super::*;
#[test]
fn explicit_confirmation_and_data_retention() {
    let i = Install::new();
    fs::write(i.dir.join("data/keep"), "household").unwrap();
    let f = FakeRunner::default();
    let o = i.run(&["uninstall", "--delete-data"], &f);
    assert_ne!(o.code, 0);
    assert!(o.stderr.contains("--yes"));
    assert!(f.calls().is_empty());
    let (o, c) = i.script(&["uninstall", "--yes"], vec![ok("")]);
    success(&o);
    assert_eq!(c.len(), 1);
    assert_eq!(i.args(&c[0]), ["down"]);
    assert_eq!(
        fs::read_to_string(i.dir.join("data/keep")).unwrap(),
        "household"
    );
    let (o, c) = i.script(
        &["uninstall", "--yes", "--delete-data"],
        vec![ok(""), ok("")],
    );
    success(&o);
    assert_eq!(i.args(&c[1]), ["down", "--volumes"]);
    assert!(!i.dir.join("data").exists());
    assert_eq!(fs::read_dir(i.dir.join("backups")).unwrap().count(), 0);
    assert!(i.dir.join(".env").is_file());
}
#[test]
fn refuses_nested_link_before_stopping_or_deleting_any_file() {
    let i = Install::new();
    fs::create_dir(i.dir.join("backups/nested")).unwrap();
    fs::write(i.root.join("outside"), "untouched").unwrap();
    symlink(i.root.join("outside"), i.dir.join("backups/nested/link")).unwrap();
    fs::write(i.dir.join("data/first"), "untouched").unwrap();
    let (o, c) = i.script(&["uninstall", "--delete-data", "--yes"], vec![]);
    assert_ne!(o.code, 0);
    assert!(c.is_empty());
    assert!(i.dir.join("data/first").exists());
    assert!(i.root.join("outside").exists());
}
#[test]
fn rejects_all_installer_symlink_locations_even_if_dangling() {
    for name in [
        "data",
        "backups",
        ".env",
        "compose.yaml",
        "compose.override.yaml",
    ] {
        let i = Install::new();
        let target = i.dir.join(name);
        if target.is_dir() {
            fs::remove_dir(&target).unwrap();
        } else if target.is_file() {
            fs::remove_file(&target).unwrap();
        }
        symlink("absent", &target).unwrap();
        let f = FakeRunner::default();
        assert_ne!(i.run(&["uninstall", "--delete-data", "--yes"], &f).code, 0);
        assert!(f.calls().is_empty());
    }
    let i = Install::new();
    let link = i.root.join("alias");
    symlink(&i.dir, &link).unwrap();
    let f = FakeRunner::default();
    let dir = format!("{}/", link.display());
    assert_ne!(i.run(&["--dir", &dir, "uninstall", "--yes"], &f).code, 0);
    assert!(f.calls().is_empty());
}

#[test]
fn deletes_initialized_catalog() {
    for id in ["initial", "A1_b-2"] {
        let i = Install::new();
        let target = format!("catalogs/{id}");
        let generation = i.dir.join("data").join(&target);
        fs::create_dir_all(&generation).unwrap();
        fs::write(generation.join("book"), "owned").unwrap();
        symlink(target, i.dir.join("data/current")).unwrap();
        let (o, _) = i.script(
            &["uninstall", "--delete-data", "--yes"],
            vec![ok(""), ok("")],
        );
        success(&o);
        assert!(!i.dir.join("data").exists());
    }
}
#[test]
fn refuses_tampered_pointer_and_lookalikes_before_shutdown() {
    for (name, target) in [
        ("data/current", "/tmp"),
        ("data/current", "../outside"),
        ("data/current", "catalogs/../etc"),
        ("data/current", "catalogs//initial"),
        ("data/current", "catalogs/initial/"),
        ("data/current", "catalogs/-bad"),
        ("data/current", "catalogs/é"),
        ("data/nested/current", "catalogs/initial"),
        ("data/catalogs", "catalogs/initial"),
        ("backups/current", "catalogs/initial"),
    ] {
        let i = Install::new();
        let link = i.dir.join(name);
        fs::create_dir_all(link.parent().unwrap()).unwrap();
        symlink(target, &link).unwrap();
        if name != "data/current" {
            symlink("catalogs/initial", i.dir.join("data/current")).unwrap();
        }
        let (o, c) = i.script(&["uninstall", "--delete-data", "--yes"], vec![]);
        assert_ne!(o.code, 0, "{name} -> {target}");
        assert!(c.is_empty());
        assert!(link.is_symlink());
        assert!(i.dir.join("data/current").is_symlink());
    }
}
