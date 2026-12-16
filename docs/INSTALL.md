# Installation guide — Linux Mint, Ubuntu and Arch-based distributions

This guide covers, in order of preference, the public Launchpad PPA, the native
Debian package of **esword4linux v0.8.0** and, as an alternative, a source
installation. The `.deb` and the PPA are for Debian/Ubuntu-based systems; the
source installation also runs on Arch-based distributions with their own package
names. All of them keep profile data in the new local registries and never
modify the e-Sword modules folder.

The v0.8.0 candidate can be built from this tree; the PPA still carries the
0.7.0 package. Binary publication of 0.8.0 requires separate authorization.

## Launchpad PPA (recommended on Ubuntu 24.04 LTS)

The public PPA is the simplest way to install and keep the application updated
on a supported Ubuntu system:

```bash
sudo apt update
sudo apt install software-properties-common
sudo add-apt-repository ppa:felotrrs/esword4linux
sudo apt update
sudo apt install esword4linux
```

PPA page: <https://launchpad.net/~felotrrs/+archive/ubuntu/esword4linux>

APT repository used by the PPA:

```text
https://ppa.launchpadcontent.net/felotrrs/esword4linux/ubuntu noble main
```

> **Public third-party PPA.** `ppa:felotrrs/esword4linux` is hosted on
> Launchpad by the project, **not** an official Ubuntu repository. Ubuntu does
> not review or support its packages.

### Verified target

- **Ubuntu 24.04 LTS (noble), amd64**. The latest published PPA package remains
  `0.7.0-1`; the `0.8.0-3` candidate requires separate authorization.
- **Lubuntu 24.04** was tested in a virtual machine with the 0.6.0 package: the
  APT installation worked and multiple Bible, dictionary and commentary modules
  loaded.
- Other Ubuntu releases, other architectures and other Linux distributions are
  **not claimed as supported**.

### Upgrade and remove

Updates use the normal APT workflow; `apt` replaces the package and keeps the
user data:

```bash
sudo apt update
sudo apt upgrade
```

```bash
sudo apt remove esword4linux
sudo add-apt-repository --remove ppa:felotrrs/esword4linux
```

The archive signing key of the PPA is published on the PPA page (fingerprint
`FE3010331F71FDFE99412A87DE0B8E55374556B0`); `add-apt-repository` fetches and
trusts it automatically.

## Native Debian package

The package installs the application in `/usr/bin/esword4linux`, its private
Python/Qt runtime in `/opt/esword4linux`, and the desktop entry, hicolor icons,
man page and license texts in their standard locations. It does not install
anything into the system Python environment and does not depend on the
distribution Qt libraries at runtime.

### Supported platforms

- Ubuntu 24.04 LTS (noble), amd64 — native `.deb` and Launchpad PPA.
- Linux Mint 22.x (Ubuntu 24.04 base), amd64 — native `.deb`.
- Lubuntu 24.04, amd64 — validated in a virtual machine with the PPA package
  (installation and module loading).

The package bundles Qt 6.12.0 built against glibc 2.34 or newer. Other Ubuntu,
Mint or Debian releases, other architectures and non-glibc systems are **not
claimed as supported** without validation. See the validation matrix at the
end of this document.

### Build prerequisites

On Ubuntu 24.04 / Linux Mint 22.x:

```bash
sudo apt update
sudo apt install -y build-essential debhelper dpkg-dev fakeroot \
    python3 python3-pip python3-yaml ca-certificates lintian
```

`lintian` is optional. The build downloads the pinned PySide6-Essentials,
shiboken6 and PyYAML wheels with SHA-256 verification; after that, use
`--offline` to rebuild without network access.

### Build the package

From the repository root:

```bash
packaging/build-deb.sh
# or: make deb
```

The build script validates the source tree and tools, prepares
`.build/wheelhouse`, runs `dpkg-buildpackage` with debhelper 13, extracts the
package into `.build/extract`, validates the recursive ELF closure and Python
imports, runs `lintian`, and writes a report.

The resulting package is:

```text
dist/deb/esword4linux_<version>_amd64.deb
```

`<version>` is the Debian revision from `debian/changelog`. The latest package
published in the PPA is `esword4linux_0.7.0-1_amd64.deb`; the `0.8.0-3`
binary is a local candidate until publication is authorized separately.

Useful variants:

```bash
packaging/build-deb.sh --offline       # reuse .build/wheelhouse
packaging/build-deb.sh --no-lintian    # skip lintian
packaging/build-deb.sh --wheelhouse /path/to/wheels
```

### Build the Debian source package

The source package embeds the three pinned wheels in the upstream
`.orig.tar.xz` so a Launchpad build can assemble the private runtime without
PyPI access. The wheels stay out of Git; the source builder copies them from
the validated `.build/wheelhouse`:

```bash
make deb-src           # requires a clean Git tree
make deb-src-verify    # also rebuilds the .deb offline
```

Artifacts are written to `dist/src/` (`<version>` comes from
`debian/changelog`, e.g. `0.8.0-3`):

```text
esword4linux_<upstream>.orig.tar.xz
esword4linux_<version>.debian.tar.xz
esword4linux_<version>.dsc
esword4linux_<version>_source.changes
esword4linux_<version>_source.buildinfo
```

`dpkg-source` never creates the orig for `3.0 (quilt)`; `packaging/build_source.py`
creates it deterministically (sorted tar, fixed mtime, `xz -6 -T1`), excludes
`debian/`, and verifies the archive contents, checksums and wheel hashes.
`make deb-src-verify` unpacks the resulting `.dsc` and rebuilds the binary
inside `unshare -rn`, proving that no network access is needed.

To validate uncommitted work without committing it:

```bash
packaging/build_source.py --allow-dirty
```

That result is explicitly **not publication-ready** and is marked with
`dist/src/NOT-PUBLICATION-READY.txt`. Only tracked changes are included:
untracked files must be committed before they appear in the source package.
Packages are unsigned by default; signing (`--sign-key KEYID`) and any upload
remain manual steps.

> **PPA-only.** Prebuilt wheels in the upstream tarball are acceptable for a
> Launchpad PPA, but they are not directly suitable for the Debian or Ubuntu
> main archives without a source-policy exception.

Licensing evidence for the embedded Qt/PySide6 runtime is in
`docs/licensing/`; the installed package includes
`/usr/share/doc/esword4linux/LGPL-COMPLIANCE.md`. The source correspondence is
currently `PARTIAL`: the official source archives are identified and hash-
verified, but the wheel build attestation and a full from-source rebuild test
are outstanding.

The private runtime can also be staged independently of Debian (the same
assembly is intended for a future AppImage):

```bash
python3 packaging/stage_runtime.py \
    --wheelhouse .build/wheelhouse \
    --dest /tmp/esword4linux-runtime
python3 packaging/validate_runtime.py --root /tmp/esword4linux-runtime
```

### Install

Install the package you built:

```bash
sudo apt install ./dist/deb/esword4linux_<version>_amd64.deb
```

To install the latest **published** PPA package instead, download
`0.7.0-1` and install the file:

```bash
curl -L -O https://ppa.launchpadcontent.net/felotrrs/esword4linux/ubuntu/pool/main/e/esword4linux/esword4linux_0.7.0-1_amd64.deb
sudo apt install ./esword4linux_0.7.0-1_amd64.deb
```

The `0.8.0-3` candidate built locally is not published; uploading it to the PPA requires separate authorization.

Then launch **esword4linux** from the desktop menu or run:

```bash
esword4linux
```

On first run the application asks for the folder that contains your e-Sword
modules. No modules are bundled. Cancelling the folder dialog exits cleanly.

### Upgrade

Install the newer `.deb` with the same command; `dpkg`/`apt` replaces the
private runtime and keeps `~/.esword4linux/` intact:

```bash
sudo apt install ./esword4linux_<new-version>_amd64.deb
```

### Remove

```bash
sudo apt remove esword4linux
```

Removal deletes only package-owned files. It does **not** delete:

- `~/.esword4linux/` (profile registry, preferences and `library.db`),
- your e-Sword modules folder.

To remove the remaining user data explicitly:

```bash
rm -rf ~/.esword4linux
```

`apt purge` behaves like `apt remove` for these paths: they are user data, not
package conffiles.

### Runtime dependencies

`dpkg-shlibdeps` derives the versioned system library dependencies from the
staged ELF closure. They include the XCB and X11 libraries, Wayland client
libraries, EGL/GL, fontconfig/freetype, glib, dbus, zlib and the C/C++ runtime.
The package depends on `python3 (>= 3.10)` and `python3 (<< 3.16)`; the Python
interpreter itself comes from the distribution. It also depends on
`hicolor-icon-theme` so the installed icons are discoverable. It recommends
`fonts-noto-core` (the default interface and Scripture families) and
`xdg-utils` (the "open modules folder" action uses
`QDesktopServices`/`xdg-open`).

The private runtime includes PySide6-Essentials 6.12.0, shiboken6 6.12.0, Qt
6.12.0 (Core/Gui/Widgets/DBus/XcbQpa/WaylandClient/Svg/OpenGL), ICU 73 and
pure-Python PyYAML 6.0.3. See
[`packaging/runtime-manifest.yaml`](../packaging/runtime-manifest.yaml) for the
full inventory and the rationale for every retained or excluded Qt component.

The Debian package declares `libgcrypt20` for the native Twofish engine. The
default is `ESWORD4LINUX_NATIVE_CRYPTO=auto`: the application uses libgcrypt
automatically when it is available and falls back to the vendored Python
implementation for exceptional infrastructure failures. No user configuration
is required. `off` is the technical rollback and `required` is the strict
diagnostic mode that fails explicitly when libgcrypt is absent or
incompatible. The selector, manual comparison commands and rollback are
documented in [`docs/NATIVE-CRYPTO.md`](NATIVE-CRYPTO.md).

### X11 and Wayland

The private Qt runtime contains both the xcb and Wayland platform plugins plus
their GL/EGL, shell, decoration and input-context integrations. The launcher
does not force `QT_QPA_PLATFORM`; Qt selects the platform from the session.

On a Wayland session that also has XWayland, force the native backend if
desired:

```bash
QT_QPA_PLATFORM=wayland esword4linux
```

Force X11/XWayland:

```bash
QT_QPA_PLATFORM=xcb esword4linux
```

### Known limitations

- The package is `amd64` only. The pinned PySide6 wheel is x86_64 and
  `manylinux_2_34`.
- Ubuntu 24.04, Linux Mint 22.x and Ubuntu 26.04 (community-tested, see the
  validation matrix) were exercised. Other future releases are not claimed
  compatible.
- Building needs `python3-pip`: the wheelhouse step runs
  `python3 -m pip download --require-hashes` against the system interpreter, and
  `pip` is not part of the `python3` package. `python3-yaml` is a separate
  `Build-Depends`, used by `packaging/validate_runtime.py`, not by `pip`.
  (The virtual-environment isolation that hides distribution packages from a
  resolved environment is PEP 405; PEP 470 is unrelated.) `build-deb.sh`
  reports the missing `pip` explicitly.
- X11 launch was validated. Wayland was validated with the Weston 13 headless
  and kiosk backends (platform plugin loaded, window process alive); a full
  desktop compositor session (GNOME/KDE/wlroots) was not available in the
  build environment. See the validation matrix.
- The package intentionally installs its private runtime under `/opt`, which
  is reflected by a documented `lintian` override (`dir-or-file-in-opt`).
- A real e-Sword module corpus was not available during packaging. Runtime
  checks used synthetic Bible, commentary and map modules (including FTS5
  search and PNG/JPEG/WebP images). Real-corpus tests remain opt-in through
  `ESWORD4LINUX_TEST_CORPUS`.

## Source installation (alternative)

### Verified environment

The commands and package names below were verified against:

- **Linux Mint 22.3** (Ubuntu 24.04/noble base)
- **Python 3.12.3**
- **Cinnamon / X11**
- The actual PySide6 Qt plugin `libqxcb.so` from the project virtual environment

The project declares Python 3.10 or newer. Other Mint or Ubuntu releases were
**not verified** for v0.8.0. In particular, Wayland was not verified; the
PySide6 package does include a Wayland platform plugin.

On Python 3.14 and newer, pip skips PySide6 releases that do not publish a
wheel for that interpreter, so `make install` installs **PySide6 6.10.1 or
newer** even though the declared floor is 6.6. The current PySide6 release
supports Python 3.10–3.15. This path is not part of the project's validated
matrix.

### 1. Install system dependencies

Update the package index and install Python and the Qt runtime libraries:

```bash
sudo apt update
sudo apt install -y python3 python3-venv
sudo apt install -y libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0 \
    libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 \
    libxcb-render-util0 libxcb-shape0 libxcb-xkb1
```

If you will install from Git or use the `make` commands, also install:

```bash
sudo apt install -y git make
```

If you use the command-line archive examples, also install `curl` and `unzip`:

```bash
sudo apt install -y curl unzip
```

Notes:

- `python3-pip` is not required for the source installation. `make install`
  creates the virtual environment and uses the `pip` inside it. `run.sh` only
  launches an existing, complete environment and diagnoses it otherwise.
- `git` is only needed for the Git installation method.
- `make` is only needed for `make install`, `make run`, `make desktop`,
  `make test`, `make scan`, `make encrypted`, `make dedup`, `make drift` and
  `make clean`.
- Do not run the application or `make desktop` with `sudo`. Everything is
  installed under your user account.

### Arch-based distributions (experimental)

The source installation works on Arch-based distributions. This is
**community-tested, not validated by the project**: a single session on
**Artix Linux** (rolling, Python 3.14.10, X11) exercised `run.sh`, the test
suite, the first-run dialog, a catalog scan and encrypted modules. Arch
Linux, EndeavourOS, CachyOS and Manjaro share the commands below but were not
run. Wayland sessions are untested.

The interpreter and the command-line tools are the packages below. The Qt
runtime libraries are **not** dependencies of `python` or `git`; on a system
without an Xorg/desktop stack they have to be installed explicitly:

```bash
# interpreter and command-line tools
sudo pacman -S --needed python git make curl unzip

# Qt runtime libraries (skip the ones your desktop already provides)
sudo pacman -S --needed libx11 libxcb xcb-util xcb-util-cursor \
    xcb-util-image xcb-util-keysyms xcb-util-renderutil xcb-util-wm \
    libxkbcommon libxkbcommon-x11 libglvnd mesa
```

Notes specific to Arch-based systems:

- The interpreter is `python`, not `python3`. `python` includes `venv` and
  `ensurepip`, so there is no `python3-venv` equivalent to install.
- The package names above were checked against the official Arch package file
  lists and against the direct `NEEDED` entries of the PySide6 6.12
  `libqxcb.so` (2026-12-10). `libxcb` provides the core `libxcb`,
  randr, render, shape, shm, sync, xfixes and xkb libraries; `xcb-util`
  provides `libxcb-util`; `xcb-util-image`, `xcb-util-keysyms` and
  `xcb-util-renderutil` provide their matching libraries; `xcb-util-wm`
  provides `libxcb-icccm`; and `xcb-util-cursor` provides `libxcb-cursor`.
  `libX11`/`libX11-xcb` come from `libx11`, `libxkbcommon*` from their
  packages, and `libGL.so.1` from `libglvnd` (with a driver such as `mesa`).
  The plugin will not start without `xcb-util-cursor`.
- This list was **not** validated by a clean Arch or Artix installation. It is
  a package-name check against the official repositories and the plugin's
  direct `NEEDED` entries, not a claim that the installation was re-run.
- If Qt still reports that the `xcb` platform plugin cannot be loaded, list
  the unresolved libraries with `ldd` (see *Qt cannot load the `xcb` platform
  plugin* below) and ask pacman which package owns each one. Use pacman's own
  file database:

  ```bash
  sudo pacman -Fy
  pacman -F <library name>
  ```

  `pkgfile` is a **different** tool with its own database. If you prefer it,
  update and query that database instead; do not mix it with `pacman -F`:

  ```bash
  sudo pacman -S --needed pkgfile
  sudo pkgfile -u
  pkgfile <library name>
  ```

  Do not use `pacman -Sy <package>`: it updates only part of the system and
  can leave Arch in a partial-upgrade state. Update with `sudo pacman -Syu`
  first if the package databases are stale.

Then continue with step 2. `make install` creates `.venv` and installs
PySide6 and PyYAML from PyPI exactly as on Debian/Ubuntu.

### 2. Install the application

### Option A — from Git

```bash
git clone https://github.com/felotrrs/esword4linux.git
cd esword4linux
make install
./run.sh
```

`make install` creates `.venv` and installs PySide6-Essentials, PyYAML and the
development test dependencies from PyPI. `./run.sh` then opens the application.
It never creates or updates the environment by itself: if `.venv` is missing or
incomplete it prints the exact `make install` / `make deps` command and exits.

### Option B — from a source ZIP/TAR archive

Download the v0.8.0 candidate source archive:

- [esword4linux v0.8.0 tar.gz](https://github.com/felotrrs/esword4linux/archive/refs/tags/v0.8.0.tar.gz)
- [esword4linux v0.8.0 zip](https://github.com/felotrrs/esword4linux/archive/refs/tags/v0.8.0.zip)

Extract it with your file manager, or from a terminal:

```bash
curl -L -o esword4linux-v0.8.0.tar.gz \
  https://github.com/felotrrs/esword4linux/archive/refs/tags/v0.8.0.tar.gz
tar -xzf esword4linux-v0.8.0.tar.gz
cd esword4linux-0.8.0
make install
./run.sh
```

For the ZIP archive:

```bash
curl -L -o esword4linux-v0.8.0.zip \
  https://github.com/felotrrs/esword4linux/archive/refs/tags/v0.8.0.zip
unzip esword4linux-v0.8.0.zip
cd esword4linux-0.8.0
make install
./run.sh
```

The command-line examples use `curl`, `tar` and `unzip`; a graphical file
manager and archive tool work as well. The extracted folder is named
`esword4linux-0.8.0`.

### 3. First launch and offline use

The first installation needs Internet access because `make install` downloads
PySide6-Essentials and PyYAML from PyPI. Once `.venv` exists and imports work,
normal launches do not need network access; `run.sh` never contacts the network.

On first launch, the application asks for the folder containing your e-Sword
modules. Select the folder that contains your `.bblx`, `.bbli`, `.cmtx`,
`.cmti`, `.dctx`, `.lexi`, `.refx`, `.topx`, `.devx`, `.harx`, `.mapx`,
`.twm`, etc. files. If you cancel, the application exits. You can change the
folder later from **File → Change modules folder**.

The modules folder is opened read-only. The catalog, settings and search index
live outside it.

### 4. Launch the application

From the checkout:

```bash
./run.sh
```

Or, after `make install`:

```bash
make run
```

### Desktop launcher

After `make install` has created `.venv`, run:

```bash
make desktop
```

This creates:

- `~/.local/share/applications/esword4linux-dev.desktop` (DEV name and ID, so
  it does not collide with an installed package)
- `~/.local/share/icons/hicolor/<size>/apps/esword4linux.png` (16–512 px)

The desktop entry runs `run.sh` from the **current checkout path**. If you move
or delete the checkout, the launcher stops working. Run `make desktop` again
from the new location to repair it.

The menu entry may take a moment to appear. If it does not, log out and back in,
or run:

```bash
gtk-update-icon-cache -f -t ~/.local/share/icons/hicolor 2>/dev/null || true
update-desktop-database ~/.local/share/applications 2>/dev/null || true
```

### 5. Uninstall

A source checkout has no system-wide installer and no `make uninstall` target.
The application runs from the checkout, so removal is manual. (When the
application was installed from the PPA or from a `.deb`, use
`sudo apt remove esword4linux` instead.)

1. Delete the checkout directory (for example `esword4linux` or
   `esword4linux-0.7.0`).
2. If you ran `make desktop`, remove the desktop entry and icons:

   ```bash
   rm -f ~/.local/share/applications/esword4linux-dev.desktop
   rm -f ~/.local/share/icons/hicolor/*/apps/esword4linux.png
   gtk-update-icon-cache -f -t ~/.local/share/icons/hicolor 2>/dev/null || true
   update-desktop-database ~/.local/share/applications 2>/dev/null || true
   ```

The following DEV user data is **preserved** by default:

| Path | Contents |
|---|---|
| `<repo>/.esword4linux/profiles.json` | DEV profile registry |
| `<repo>/.esword4linux/profiles/<profile>/` | DEV `config.json`, `library.db` and `updates.json` |

Remove them only if you want a completely clean uninstall:

```bash
rm -rf <repo>/.esword4linux
```

Your e-Sword modules folder is never modified by esword4linux. Delete it only
if you want to remove your own modules.

`make clean` removes only `.pytest_cache` and Python bytecode. It does **not**
remove `.venv`, the profile registries, the modules folder, the desktop
entry or the icons. Remove `.venv` explicitly only when you want to reinstall.

## Troubleshooting

### The installed application does not start

Run it from a terminal to see the diagnostic:

```bash
esword4linux
```

The launcher reports a missing graphical session, an incomplete private
runtime, an unsupported Python version or a missing interpreter. To inspect Qt
plugin loading:

```bash
QT_DEBUG_PLUGINS=1 esword4linux
```

Check the private X11 plugin and its system libraries:

```bash
ldd /opt/esword4linux/python/PySide6/Qt/plugins/platforms/libqxcb.so | grep "not found"
ldd /opt/esword4linux/python/PySide6/Qt/plugins/platforms/libqwayland.so | grep "not found"
```

If a library is listed as `not found`, reinstall the package or report the
missing package name. The build-time validator checks the same closure for
every staged ELF object.

### Wayland: the application runs through XWayland

Qt may choose xcb when both `DISPLAY` and `WAYLAND_DISPLAY` are set. This is
normal on Wayland sessions with XWayland. To force the native backend:

```bash
QT_QPA_PLATFORM=wayland esword4linux
```

If the Wayland plugin cannot connect, the launcher/Qt prints
`Failed to create wl_display`; verify that `WAYLAND_DISPLAY` is set and that the
compositor is running.

### `python3 -m venv` fails

Symptom:

```text
No module named venv
```

or:

```text
ensurepip is not available
```

Install the virtual-environment package, remove any partial environment and
retry:

```bash
sudo apt install -y python3-venv
rm -rf .venv
./run.sh
```

On Arch-based systems `venv` is part of the `python` package; reinstall it and
retry:

```bash
sudo pacman -S python
rm -rf .venv
./run.sh
```

### Qt cannot load the `xcb` platform plugin

Typical symptom:

```text
qt.qpa.plugin: Could not load the Qt platform plugin "xcb" in "" even though it was found.
```

Install the Qt runtime libraries from step 1, then check for unresolved
libraries:

```bash
ldd .venv/lib/python*/site-packages/PySide6/Qt/plugins/platforms/libqxcb.so \
  | grep "not found"
```

If the command prints nothing, all linked libraries are resolved. If it prints
a library name, install the matching `libxcb-*` or related package from step 1.

### `make: command not found`

Install `make`:

```bash
sudo apt install -y make
```

On Arch-based systems:

```bash
sudo pacman -S make
```

### The first run fails while downloading dependencies

The first installation needs PyPI access. Check the network, proxy settings or
package mirror, then retry:

```bash
rm -rf .venv
make install
```

### The desktop entry does not appear

Run `make desktop` again from the checkout, then log out and back in. Verify
that the file exists:

```bash
ls -l ~/.local/share/applications/esword4linux-dev.desktop
```

### The launcher stopped working after moving the project

The desktop entry contains the checkout path. Run `make desktop` from the new
location.

## Distribution status and validation matrix

| Distribution | Session | Method | Status |
|---|---|---|---|
| Ubuntu 24.04 LTS (Lubuntu 24.04 VM) | X11 | APT from the Launchpad PPA (`0.5.2-3`) | Validated: installation and multiple Bible, dictionary and commentary modules load |
| Linux Mint 22.3 (Ubuntu 24.04 base) | X11 | Native `.deb`, xcb plugin | Validated |
| Linux Mint 22.3 (Ubuntu 24.04 base) | Wayland | Native `.deb`, Weston 13 headless/kiosk | Wayland plugin + window process validated; full desktop session not validated |
| Ubuntu 24.04 LTS (clean container) | X11 via Xvfb | Native `.deb` `0.7.0-1`, upgrade from `0.6.0-1` | Validated: install/upgrade, settings preserved, default `auto` probe used libgcrypt, launcher stayed running |
| Ubuntu 24.04 LTS | Wayland | Native `.deb` from a file | Not validated in a clean VM |
| Artix Linux (rolling), Python 3.14.10 | X11 | Source (`./run.sh`), PySide6 6.12 | Community-tested at that time, not validated by the project and not a statement about current `main`: the `make test` run recorded then reported 335 passed, 36 skipped; first run, catalog scan, and encrypted Bible, commentary, dictionary, lexicon, book and devotional modules read and indexed |
| Ubuntu 26.04 LTS (Lubuntu 26.04.1 VM), Python 3.14.4 | X11 | Native `.deb` built from a source snapshot, xcb plugin | Community-tested, not validated by the project: `packaging/build-deb.sh --no-lintian` succeeds (debhelper 13.31), the package installs with `apt`, no unresolved libraries in `libqxcb.so`, the launcher rejects a missing display, and all 53 module files of a real library are classified (one is a 0-byte file) |

A `.deb` build is not a substitute for runtime validation. The table records
what was actually exercised; do not claim a row that was not run.

The test counts in the table are a **historical snapshot of the revision used
in that session**, not the current project baseline. The suite grows with new
regressions and fixes, so this table is not updated automatically by later
commits; `README.md` and `README.es.md` link here instead of repeating the
counts.

### Encrypted modules

The encrypted modules in the Artix row were read with **Index → Decrypt
encrypted modules** (or `make encrypted`), which is the supported order for
bulk work:

- **Bibles** keep their `Bible.Scripture` ciphertext. Opening one without the
  index decrypts only the chapters that are displayed; the indexer decrypts the
  whole book set with a process pool.
- **Commentaries, dictionaries, lexicons, books and devotionals** store their
  content columns as SQLitePlus blobs. Opening one and opening its entries
  works without an index; indexing it makes it searchable.
- A module with a different SQLitePlus key fails explicitly
  (`empty decryption (wrong SQLitePlus key?)`) instead of showing empty pages.
- Encrypted **maps** (`.mapx`): reading a map decrypts only the selected
  picture.

Wayland was not tested.

## Startup diagnostics

For a real-library startup measurement, copy the profile and cache so the
application's normal configuration is untouched, then run the opt-in probe:

```bash
SESSION=/tmp/esw-session
mkdir -m 700 "$SESSION"
eval "$(.venv/bin/python tools/test_session.py \
  --root "$SESSION" --adopt-existing)"

mkdir -p "$XDG_CONFIG_HOME/esword4linux-test" \
  "$XDG_CACHE_HOME/esword4linux-test"
# Copy the profile's library.db, never the live file.
cp -a ~/.esword4linux/profiles/<profile>/library.db \
  "$XDG_CACHE_HOME/esword4linux-test/library.db"
python3 - <<'PY'
import json, os, pathlib
p = pathlib.Path(os.environ["XDG_CONFIG_HOME"]) / "esword4linux-test" / "settings.json"
p.write_text(json.dumps({
    "resources_dir": os.environ.get("ESWORD4LINUX_DIAG_MODULES", ""),
    "cache_dir": str(pathlib.Path(os.environ["XDG_CACHE_HOME"]) / "esword4linux-test"),
}, indent=2) + "\n")
PY

.venv/bin/python tools/startup_diagnose.py \
  --cache-dir "$XDG_CACHE_HOME/esword4linux-test" \
  --out /tmp/esw-startup-1.json
```

The tool requires the TEST session, refuses a cache outside its authorized
root and refuses the real PROD cache. It requires `--cache-dir`, and closes the
window through the normal safe worker shutdown. It writes no module names,
paths, text or keys; only counts and phase timings.

Repeat 3–5 times with the same copies (warm) or with a fresh cache copy
(cold), and share only the JSON files. The report contains phase timings and
counts (workspaces, module opens/evictions, library/Bible loads) but never
module text, keys, paths to private content or Bible verses. Use the worktree
that contains the code under test; do not run the probe against the owner's
normal profile and do not clear global system caches.

## Unresolved technical uncertainty

- No full desktop Wayland compositor session (GNOME/KDE/wlroots) was available;
  validation used Weston 13 headless/kiosk.
- The Launchpad PPA was validated on a Lubuntu 24.04 virtual machine. A clean
  Ubuntu 24.04 desktop VM and a Linux Mint VM with the PPA package remain
  outstanding, as does every architecture other than amd64.
- The upgrade from `0.6.0-1` to `0.7.0-1` was validated in an isolated Ubuntu
  24.04 container, not on a full desktop VM.
- The source installation has no `make uninstall` target; the manual commands
  above are its documented removal method.
