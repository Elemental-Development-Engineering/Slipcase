use crate::{
    Env, Result,
    install_dir::{InstallDir, path_str},
    json::{self, JsonValue},
    runner::{Call, CommandRunner, Mode, Output, Program},
};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};

pub(crate) struct Host<'a> {
    pub install: InstallDir,
    pub runner: &'a dyn CommandRunner,
    pub env: &'a Env,
}
impl Host<'_> {
    pub fn call(&self, program: Program, args: &[&str], mode: Mode) -> Result<Output> {
        let o = self.runner.execute(&Call {
            program,
            args: args.iter().map(|s| s.to_string()).collect(),
            cwd: self.install.path.clone(),
            mode,
        })?;
        if o.code == 0 { Ok(o) } else { Err(o) }
    }
    pub fn docker(&self, args: &[&str]) -> Result<Output> {
        self.call(Program::Docker, args, Mode::Capture)
    }
    fn compose_mode(&self, args: &[&str], mode: Mode) -> Result<Output> {
        let dir = path_str(&self.install.path)?;
        let base = self.install.path.join("compose.yaml");
        let over = self.install.path.join("compose.override.yaml");
        let mut argv = vec![
            "compose",
            "-p",
            &self.install.project,
            "--project-directory",
            dir,
            "-f",
            path_str(&base)?,
        ];
        if self.install.has_override {
            argv.extend(["-f", path_str(&over)?]);
        }
        argv.extend(args);
        self.call(Program::Docker, &argv, mode)
    }
    pub fn compose(&self, args: &[&str]) -> Result<Output> {
        self.compose_mode(args, Mode::Capture)
    }
    pub fn preflight(&self) -> Result<()> {
        let endpoint = match (&self.env.docker_context, &self.env.docker_host) {
            (ctx, Some(h)) if ctx.as_deref().unwrap_or("").is_empty() && !h.is_empty() => h.clone(),
            _ => {
                self.docker(&[
                    "context",
                    "inspect",
                    "--format",
                    "{{.Endpoints.docker.Host}}",
                ])?
                .stdout
            }
        };
        if !endpoint.trim().starts_with("unix://") {
            return Err("select a local Docker daemon".into());
        }
        let label = format!("label=com.docker.compose.project={}", self.install.project);
        let projects = self.docker(&[
            "ps",
            "-a",
            "--filter",
            &label,
            "--format",
            r#"{{.Label "com.docker.compose.project.working_dir"}}"#,
        ])?;
        let dir = path_str(&self.install.path)?;
        if projects.stdout.lines().any(|l| !l.is_empty() && l != dir) {
            return Err("Compose project is already used in another directory".into());
        }
        Ok(())
    }
    fn containers(&self) -> Result<Vec<JsonValue>> {
        let ps = self.compose(&["ps", "--format", "json", "--all", "slipcase"])?;
        let rows = json::compose_rows(&ps.stdout)?;
        for r in &rows {
            if r.get("Service").and_then(JsonValue::as_str).is_none()
                || r.get("State").and_then(JsonValue::as_str).is_none()
            {
                return Err("incomplete Compose ps record".into());
            }
        }
        Ok(rows)
    }
    fn service_states(rows: &[JsonValue]) -> impl Iterator<Item = &str> {
        rows.iter()
            .filter(|r| {
                r.get("Service").and_then(JsonValue::as_str) == Some("slipcase")
                    && !r
                        .get("Labels")
                        .and_then(JsonValue::as_str)
                        .unwrap_or("")
                        .split(',')
                        .any(|s| {
                            s.trim()
                                .eq_ignore_ascii_case("com.docker.compose.oneoff=true")
                        })
            })
            .filter_map(|r| r.get("State").and_then(JsonValue::as_str))
    }
    pub fn running(&self) -> Result<bool> {
        let rows = self.containers()?;
        let mut running = false;
        for state in Self::service_states(&rows) {
            match state{
                "running"=>running=true,
                "created"|"exited"|"dead"=>{},
                _=>return Err(format!("Slipcase container state is {state}; wait for a settled service before continuing").into()),
            }
        }
        Ok(running)
    }
    pub fn admin(&self, running: bool, args: &[&str]) -> Result<Output> {
        let mut cmd = if running {
            vec!["exec", "-T", "slipcase"]
        } else {
            vec!["run", "--rm", "--no-deps", "slipcase"]
        };
        cmd.push("slipcase-admin");
        cmd.extend(args);
        self.compose(&cmd)
    }
    pub fn backup(&self, keep: Option<&str>, json: bool) -> Result<Output> {
        let mut args = vec!["backup"];
        if let Some(k) = keep {
            args.extend(["--keep", k]);
        }
        if json {
            args.push("--json");
        }
        self.admin(self.running()?, &args)
    }
    pub fn status(&self, json: bool) -> Result<Output> {
        let rows = self.containers()?;
        let state = Self::service_states(&rows).next().unwrap_or("absent");
        let running = Self::service_states(&rows).any(|s| s == "running");
        let record = self.admin(running, &["restore", "--status", "--json"])?;
        let restore = json::parse(&record.stdout)?;
        let restore_state = restore
            .get("state")
            .and_then(JsonValue::as_str)
            .ok_or("missing restore record state")?;
        let stdout = if json {
            let dir = JsonValue::String(path_str(&self.install.path)?.into());
            let project = JsonValue::String(self.install.project.clone());
            format!(
                "{{\"dir\":{dir},\"project\":{project},\"running\":{running},\"containers\":{},\"restore\":{restore}}}\n",
                JsonValue::Array(rows)
            )
        } else {
            format!(
                "{} in {}: {}\nRestore record: {restore_state}\n",
                self.install.project,
                self.install.path.display(),
                state
            )
        };
        Ok(Output { stdout, ..record })
    }
    pub fn logs(&self, follow: bool, tail: Option<u64>) -> Result<Output> {
        let mut args = vec!["logs"];
        if follow {
            args.push("--follow");
        }
        let count = tail.map(|n| n.to_string());
        if let Some(n) = count.as_deref() {
            args.extend(["--tail", n]);
        }
        args.push("slipcase");
        self.compose_mode(&args, Mode::Stream)
    }
    pub fn doctor(&self, json: bool) -> Result<Output> {
        self.docker(&[
            "info",
            "--format",
            "{{.OperatingSystem}} {{.SecurityOptions}}",
        ])?;
        let version = self.compose(&["version", "--short"])?;
        if !supported_version(version.stdout.trim()) {
            return Err("Docker Compose 2.24+ is required".into());
        }
        self.admin(
            self.running()?,
            if json {
                &["doctor", "--json"]
            } else {
                &["doctor"]
            },
        )
    }
    pub fn setup_link(&self) -> Result<Output> {
        let id = self.compose(&["ps", "-q", "slipcase"])?.stdout;
        let id = id.trim();
        if id.is_empty() || !id.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err("Slipcase is not running".into());
        }
        let started = self
            .docker(&["inspect", "--format", "{{.State.StartedAt}}", id])?
            .stdout;
        let scheme = self.probe("setup")?.stdout;
        let scheme = match scheme.trim() {
            "claimed" => return Err("setup is already complete".into()),
            s @ ("http" | "https") => s,
            _ => return Err("invalid setup status".into()),
        };
        let port = self.compose(&["port", "slipcase", "8080"])?.stdout;
        let mut addr: SocketAddr = port
            .lines()
            .next()
            .unwrap_or("")
            .parse()
            .map_err(|_| "invalid published address")?;
        if addr.ip().is_unspecified() {
            addr.set_ip(if addr.is_ipv4() {
                IpAddr::V4(Ipv4Addr::LOCALHOST)
            } else {
                IpAddr::V6(Ipv6Addr::LOCALHOST)
            });
        }
        let logs = self
            .compose(&[
                "logs",
                "--no-color",
                "--no-log-prefix",
                "--since",
                started.trim(),
                "slipcase",
            ])
            .map_err(|o| Output::error(o.code, "could not read setup code from logs"))?;
        let code = logs
            .stdout
            .lines()
            .chain(logs.stderr.lines())
            .filter_map(setup_code)
            .next_back()
            .ok_or("no setup code found for the current container start")?;
        Ok(Output::ok(format!("{scheme}://{addr}/setup#code={code}\n")))
    }
    pub fn probe(&self, mode: &str) -> Result<Output> {
        self.compose(&["exec", "-T", "slipcase", "python", "-c", PROBE, mode])
    }
}
fn setup_code(line: &str) -> Option<&str> {
    let s = line
        .split_once("SLIPCASE SETUP CODE: ")?
        .1
        .split_whitespace()
        .next()?;
    (s.len() == 14
        && s.split('-').count() == 3
        && s.split('-').all(|g| {
            g.len() == 4
                && g.bytes()
                    .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
        }))
    .then_some(s)
}
fn supported_version(v: &str) -> bool {
    let mut parts = v.strip_prefix('v').unwrap_or(v).splitn(3, '.');
    let integer = |s: &str| {
        s.parse::<u32>()
            .ok()
            .filter(|_| s.bytes().all(|b| b.is_ascii_digit()))
    };
    let major = parts.next().and_then(integer);
    let minor = parts.next().and_then(integer);
    let patch = parts
        .next()
        .is_some_and(|p| p.starts_with(|c: char| c.is_ascii_digit()));
    matches!((major, minor), (Some(3..), Some(_)) | (Some(2), Some(24..))) && patch
}

// Mirrors install.sh. The HTTP connection stays inside the container on loopback,
// including when an operator supplies a certificate for an external hostname.
const PROBE: &str = r#"import http.client, json, os, signal, ssl, sys, time
signal.alarm(60)
tls = bool(os.getenv("TLS_CERT_FILE") and os.getenv("TLS_KEY_FILE"))
addr = ("127.0.0.1", int(os.getenv("PORT") or 8080))
def request(path):
    conn = (http.client.HTTPSConnection(*addr, timeout=2, context=ssl._create_unverified_context())
            if tls else http.client.HTTPConnection(*addr, timeout=2))
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()
if sys.argv[1] == "setup":
    status, body = request("/api/v1/setup")
    if status != 200:
        sys.exit("could not read setup status")
    print(("https" if tls else "http") if json.loads(body)["setup_required"] else "claimed")
else:
    while True:
        try:
            if request("/readyz")[0] == 200:
                break
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(1)
"#;
