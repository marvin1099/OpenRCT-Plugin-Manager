# Serve helper executable evaluation

The helper remains available in the existing `.pyz` distribution. A Linux
PyInstaller one-file executable was also built and exercised as a practical
native-packaging baseline; no bundler was added as a required dependency.

## Linux x86_64 measurement

Measured in this workspace on Linux x86_64, using PyInstaller 6.22.3 and
CPython 3.13.18. Both artifacts ran the same source revision, completed the
v1.0.0 hello handshake, and returned a successful `manager.status` response.
Cold-start values are medians of five launches of `--version`; idle values are
from a 10-second `serve` run after a protocol request. CPU accounting came from
`/proc` with 100 ticks/second resolution.

| Metric | `.pyz` with CPython 3.13.18 | PyInstaller one-file |
| --- | ---: | ---: |
| Artifact size | 39,197 bytes (38.3 KiB) | 12,748,024 bytes (12.2 MiB) |
| `--version` launch median | 0.092 s | 0.173 s |
| Idle RSS median | 27,092 KiB (26.5 MiB) | 32,440 KiB (31.7 MiB) |
| CPU ticks during 10 s idle sample | 0 | 0 |
| Protocol hello + status | passed | passed |

Zero recorded ticks is **not** a claim of zero CPU use. At this measurement
resolution it means less than one 10 ms tick over the 10-second interval
(under 0.1% of one core). RSS was stable at the sampled resolution.

The executable was about 325 times larger and had a slower median startup and
higher idle RSS. This native baseline therefore does not justify replacing or
de-emphasizing the `.pyz`. It can still be offered as a convenience for users
who do not want to install Python. The `.pyz` remains the compact option and
requires Python 3.11 or newer.

## Packaging friction and limits

- The measured PyInstaller artifact is Linux x86_64 only and embeds
  CPython 3.13.18. PyInstaller builds are target-platform/architecture
  specific; no Windows or macOS build was performed.
- Windows executable signing/SmartScreen and macOS code signing/notarization
  were not tested. PyInstaller one-file extraction can also be affected by
  antivirus policy or temporary-directory restrictions.
- Nuitka was not installed or evaluated. The PyInstaller build took about
  eight seconds locally and required no change to the manager's runtime
  dependencies or lock file.
- These figures are a small local idle/startup sample, not a portability,
  security, or long-running soak-test claim.
