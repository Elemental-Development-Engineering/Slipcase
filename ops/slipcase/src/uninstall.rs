use crate::{
    Result,
    compose::Host,
    runner::Output,
    state_machine::{StateMachine, UninstallState as S},
};
use std::{
    ffi::{CString, c_char},
    fs::{self, File, OpenOptions},
    io,
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::{
            ffi::OsStrExt,
            fs::{MetadataExt, OpenOptionsExt},
        },
    },
    path::{Path, PathBuf},
};

#[cfg(any(target_os = "linux", test))]
fn mount_paths(table: &[u8]) -> io::Result<Vec<PathBuf>> {
    use std::os::unix::ffi::OsStringExt;
    table
        .split(|&b| b == b'\n')
        .filter(|line| !line.is_empty())
        .map(|line| {
            let field = line
                .split(|&b| b == b' ')
                .nth(4)
                .ok_or_else(|| io::Error::other("invalid mountinfo"))?;
            let mut path = Vec::new();
            let mut bytes = field.iter().copied();
            while let Some(b) = bytes.next() {
                if b != b'\\' {
                    path.push(b);
                    continue;
                }
                let mut n = 0u16;
                for _ in 0..3 {
                    let octal = bytes
                        .next()
                        .filter(|b| (b'0'..=b'7').contains(b))
                        .ok_or_else(|| io::Error::other("invalid mount path escape"))?;
                    n = n * 8 + u16::from(octal - b'0');
                }
                path.push(
                    u8::try_from(n).map_err(|_| io::Error::other("invalid mount path byte"))?,
                );
            }
            Ok(PathBuf::from(std::ffi::OsString::from_vec(path)))
        })
        .collect()
}

#[cfg(target_os = "macos")]
fn mounted_dir(dir: &File, _parent: &File) -> io::Result<bool> {
    // <sys/attr.h>: request ATTR_DIR_MOUNTSTATUS alone. The fixed-size result
    // consists of its byte length and a single 32-bit mount-status bitmap.
    #[repr(C)]
    struct AttrList {
        count: u16,
        reserved: u16,
        common: u32,
        volume: u32,
        dir: u32,
        file: u32,
        fork: u32,
    }
    unsafe extern "C" {
        fn fgetattrlist(
            fd: i32,
            attrs: *const AttrList,
            buf: *mut u32,
            len: usize,
            options: std::ffi::c_ulong,
        ) -> i32;
    }
    let attrs = AttrList {
        count: 5,
        reserved: 0,
        common: 0,
        volume: 0,
        dir: 4,
        file: 0,
        fork: 0,
    };
    let mut out = [0u32; 2];
    // SAFETY: pointers remain valid throughout the call, with the declared buffer length.
    let rc = unsafe {
        fgetattrlist(
            dir.as_raw_fd(),
            &attrs,
            out.as_mut_ptr(),
            size_of_val(&out),
            0,
        )
    };
    if rc != 0 {
        return Err(io::Error::last_os_error());
    }
    if out[0] != 8 {
        return Err(io::Error::other("cannot determine mount status"));
    }
    Ok(out[1] != 0)
}

#[cfg(target_os = "linux")]
fn mounted_dir(dir: &File, parent: &File) -> io::Result<bool> {
    // mnt_id also distinguishes bind mounts on the very same filesystem.
    fn mount_id(f: &File) -> io::Result<u64> {
        let info = fs::read_to_string(format!("/proc/self/fdinfo/{}", f.as_raw_fd()))?;
        info.lines()
            .find_map(|l| l.strip_prefix("mnt_id:"))
            .and_then(|s| s.trim().parse().ok())
            .ok_or_else(|| io::Error::other("missing mount ID"))
    }
    Ok(mount_id(dir)? != mount_id(parent)?)
}

// Directory descriptors anchor each descent and unlink. If a path is replaced
// with a symlink during traversal, it cannot redirect deletion outside the tree.
#[cfg(target_os = "macos")]
const DIR_FLAGS: i32 = 0x00100000 | 0x01000000; // O_DIRECTORY | O_CLOEXEC
#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
const DIR_FLAGS: i32 = 0x10000 | 0x80000;
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
const DIR_FLAGS: i32 = 0x4000 | 0x80000;
#[cfg(target_os = "macos")]
const AT_REMOVEDIR: i32 = 0x80;
#[cfg(target_os = "linux")]
const AT_REMOVEDIR: i32 = 0x200;
unsafe extern "C" {
    fn openat(parent: i32, name: *const c_char, flags: i32, ...) -> i32;
    fn readlinkat(parent: i32, name: *const c_char, buf: *mut u8, size: usize) -> isize;
    fn unlinkat(parent: i32, name: *const c_char, flags: i32) -> i32;
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Entry {
    Data,
    Backups,
    Child,
}

/// Read the link bytes themselves. Path components would normalize invalid
/// targets such as "catalogs//initial" or "catalogs/initial/".
fn current_pointer(dir: &File, delete: bool) -> io::Result<()> {
    let mut buf = [0u8; 4096];
    // SAFETY: dir is pinned, the name is terminated, and the full buffer is writable.
    let n = unsafe {
        readlinkat(
            dir.as_raw_fd(),
            c"current".as_ptr(),
            buf.as_mut_ptr(),
            buf.len(),
        )
    };
    if n < 0 {
        let error = io::Error::last_os_error();
        if error.kind() == io::ErrorKind::NotFound {
            return Ok(());
        }
        return Err(io::Error::new(
            error.kind(),
            format!("cannot read data/current pointer: {error}"),
        ));
    }
    let target = &buf[..n as usize];
    if target.len() == buf.len()
        || !target.strip_prefix(b"catalogs/").is_some_and(|id| {
            id.first().is_some_and(u8::is_ascii_alphanumeric)
                && id
                    .iter()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        })
    {
        return Err(io::Error::other("invalid data/current catalog pointer"));
    }
    // Descriptor-relative remove_file: unlink the link itself, including if
    // the host path to data is concurrently renamed or replaced.
    if delete && unsafe { unlinkat(dir.as_raw_fd(), c"current".as_ptr(), 0) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn inspect(
    parent: &File,
    path: &Path,
    device: u64,
    mounts: &[PathBuf],
    delete: bool,
    entry: Entry,
) -> io::Result<()> {
    let name = CString::new(
        path.file_name()
            .ok_or_else(|| io::Error::other("missing entry name"))?
            .as_bytes(),
    )?;
    let m = fs::symlink_metadata(path)?;
    if m.is_symlink() || !(m.is_file() || m.is_dir()) {
        return Err(io::Error::other(format!(
            "refusing to delete link or special file {}",
            path.display()
        )));
    }
    let mount_error =
        || io::Error::other(format!("refusing to delete mount point {}", path.display()));
    if m.dev() != device || mounts.iter().any(|p| p == path) {
        return Err(mount_error());
    }
    if m.is_dir() {
        // SAFETY: parent is live, name is a single NUL-terminated entry, and the
        // flags do not create a file. A successful fd has one owner.
        let fd = unsafe {
            openat(
                parent.as_raw_fd(),
                name.as_ptr(),
                DIR_FLAGS | crate::install_dir::O_NOFOLLOW,
            )
        };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        let dir = unsafe { File::from_raw_fd(fd) };
        let pinned = dir.metadata()?;
        if (pinned.dev(), pinned.ino()) != (m.dev(), m.ino()) {
            return Err(io::Error::other("directory changed during uninstall"));
        }
        if mounted_dir(&dir, parent)? {
            return Err(mount_error());
        }
        if entry == Entry::Data {
            if mounts.contains(&path.join("current")) {
                return Err(io::Error::other("data/current is a mount point"));
            }
            current_pointer(&dir, delete)?;
        }
        for child in fs::read_dir(path)? {
            let child = child?;
            if entry == Entry::Data && child.file_name() == "current" {
                continue;
            }
            inspect(&dir, &child.path(), device, mounts, delete, Entry::Child)?;
        }
    } else if entry != Entry::Child {
        return Err(io::Error::other(
            "data directory was replaced during uninstall",
        ));
    }
    if delete && entry != Entry::Backups {
        let flags = if m.is_dir() { AT_REMOVEDIR } else { 0 };
        // SAFETY: unlinkat receives an open parent and a single entry name.
        if unsafe { unlinkat(parent.as_raw_fd(), name.as_ptr(), flags) } < 0 {
            return Err(io::Error::last_os_error());
        }
    }
    Ok(())
}
fn data_trees(dir: &Path, delete: bool) -> io::Result<()> {
    #[cfg(target_os = "linux")]
    let mounts = mount_paths(&fs::read("/proc/self/mountinfo")?)?;
    #[cfg(target_os = "macos")]
    let mounts = Vec::new();
    let parent = OpenOptions::new()
        .read(true)
        .custom_flags(DIR_FLAGS | crate::install_dir::O_NOFOLLOW)
        .open(dir)?;
    let device = parent.metadata()?.dev();
    for (name, entry) in [("data", Entry::Data), ("backups", Entry::Backups)] {
        let path = dir.join(name);
        match fs::symlink_metadata(&path) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            result => {
                result?;
            }
        }
        inspect(&parent, &path, device, &mounts, delete, entry)?;
    }
    Ok(())
}
pub(crate) fn uninstall(host: &Host<'_>, delete_data: bool, yes: bool) -> Result<Output> {
    let mut machine = StateMachine::<S>::default();
    let result = (|| {
        machine.transition(S::Confirm)?;
        if !yes {
            return Err("uninstall requires --yes".into());
        }
        host.preflight()?;
        let dir = &host.install.path;
        if delete_data {
            data_trees(dir, false)?;
        }
        machine.transition(S::StopAndRemove)?;
        host.compose(&["down"])?;
        if delete_data {
            machine.transition(S::DeleteData)?;
            // The container could have written new files between inspection and shutdown.
            data_trees(dir, false)?;
            host.compose(&["down", "--volumes"])?;
            data_trees(dir, true)?;
        }
        machine.transition(S::Completed)?;
        Ok(Output::ok(if delete_data {
            "Removed Slipcase containers, project volumes and stored data. The empty backups directory was retained.\n"
        } else {
            "Removed Slipcase containers. Configuration, volumes and data directories retained.\n"
        }))
    })();
    if result.is_err() {
        machine.transition(S::Failed)?;
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mountpoint_is_refused_even_when_device_matches() {
        let tree =
            crate::install_dir::Stage::new(&Path::new(env!("CARGO_MANIFEST_DIR")).join("target"))
                .unwrap();
        let nested = tree.0.join("backups");
        fs::create_dir(&nested).unwrap();
        let dev = fs::metadata(&tree.0).unwrap().dev();
        let err = inspect(
            &File::open(&tree.0).unwrap(),
            &nested,
            dev,
            std::slice::from_ref(&nested),
            true,
            Entry::Backups,
        )
        .unwrap_err();
        assert!(err.to_string().contains("mount point"));
        assert!(nested.is_dir());
    }
    #[test]
    fn bind_mounts_and_escaped_paths() {
        let paths =
            mount_paths(b"9 1 42:0 /a /my\\040dir/backups rw - ext4 /dev/sda rw\n").unwrap();
        assert_eq!(paths, [PathBuf::from("/my dir/backups")]);
        assert!(mount_paths(b"1 1 0:0 / /bad\\x rw").is_err());
    }
}
