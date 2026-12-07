"""Throwaway probe: report runtime facts, then serve the MCP spike app (optionally TLS)."""
import os, platform, sqlite3, sys

import pillow_heif  # noqa: F401  (must import on both arches)
from PIL import features

print(f"arch={platform.machine()} uid={os.getuid()} gid={os.getgid()} python={sys.version.split()[0]}"
      f" sqlite={sqlite3.sqlite_version} heif={pillow_heif.__version__} webp={features.check('webp')}",
      flush=True)
con = sqlite3.connect(":memory:")
con.execute("create virtual table t using fts5(x)")
print("fts5=ok", flush=True)
data = os.environ.get("DATA_DIR", "/data")
if os.path.isdir(data):
    p = os.path.join(data, "probe.txt"); open(p, "w").write("ok"); print(f"data_writable={p}", flush=True)
if os.environ.get("PROBE_ONLY"):
    sys.exit(0)
import uvicorn
kw = {}
if os.environ.get("TLS_CERT_FILE"):
    kw = {"ssl_certfile": os.environ["TLS_CERT_FILE"], "ssl_keyfile": os.environ["TLS_KEY_FILE"]}
uvicorn.run("spike_app:app", host="0.0.0.0", port=8080, **kw)  # noqa: S104
