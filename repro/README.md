# G98 reproducible Release bootstrap

This directory rebuilds a new G98/RK3588 ARM64 board from versioned source, a JSON manifest, and immutable GitHub Release assets. It does not publish a board backup and it does not adopt or erase an existing installation.

This directory ships inside the private `xiaoshouhehuoren/g98-repro` repository and is published from its `release/` folder. Keep board-specific material — live credentials, board backups, and the exporter's staging directory — out of this repository.

## Files

- `manifest.example.json`: asset names, Android image lock, application versions, and Release metadata template.
- `fetch.py`: standard-library-only downloader with size/SHA-256 checks, safe resume, and atomic promotion.
- `bootstrap.sh`: staged bootstrap for a real ARM64 board or an isolated `destdir` rehearsal.
- `verify.sh`: static rehearsal checks and live Docker/kernel/Android checks.
- `test_repro.py`: offline security tests and a complete five-instance rehearsal using tiny synthetic fixtures.
- `test_export.py`: offline tests for the golden-board exporter (archive contracts, redaction, and scan scope).
- `build_manifest.py`: fills a complete `manifest.json` from the exporter's `SHA256SUMS`, refusing a missing or drifted asset.
- `lock.json`: the pinned digest of every release asset, the out-of-band base image, and the last unattended live rebuild that passed `verify: LIVE PASS`. `verify.sh` refuses to run when it drifts from `manifest.json`. It is also published as an extra asset of the current release, so `gh release download` fetches it together with the archives; that copy is informational and the cross-check always uses the one next to `manifest.json`.
- `export-golden.sh`: the golden-board exporter that produced the v1.0.2 assets; the bootstrap never runs it.
- `../docs/PITFALLS.zh-CN.md`: every trap hit on the golden board (kernel platform-bus fix, Wi-Fi restore order, container start path, exporter pins) with symptom, cause and fix.

## Safety and privacy boundary

Never put account data, chat data, MMKV or `shared_prefs` backups, SSH/TLS private keys, API tokens, proxy credentials, `.persona-secret`, or real `wx-identities.conf` values in a Release. A SHA-256 lock provides integrity, not permission to publish sensitive content.

The bootstrap rejects dangerous asset names, archive path traversal, escaping links, private-key payloads, golden webconsole credentials, identity/configuration payloads, and unexpected template/application files. It has no anti-association or identity-rotation feature. Initial target-local identifiers are generated once and retained on a same-owner resume.

`bootstrap.sh` never reboots, clears old phone data, or adopts unowned `wx1..wx5` data. It does not run `touchd` services and does not enable historical persona, tunnel, rollback, or proxy units.

## Locked assets

`manifest.json` is generated rather than hand-edited: run `python3 build_manifest.py --export-dir <exported dir> --repository OWNER/g98-repro --tag TAG --revision <commit> --built-at <UTC>` against an exporter output directory that holds every asset plus `SHA256SUMS`. The tool refuses a missing required asset, an asset absent from `SHA256SUMS`, or a digest that does not match the bytes, and it takes each `size` from the file itself. Do not guess a size or reuse a hash from another image.

| Role | Asset name | Full provisioning |
| --- | --- | --- |
| `base-os` | `g98-rk3588-armbian-arm64.img.gz` | Optional/reserved; pinned by `lock.json`, never flashed by these scripts |
| `android-image` | `android-13-fuxi-v14-arm64.tar.gz` | Required |
| `android-runtime-template` | `android-runtime-template.tar.gz` | Required |
| `kernel` | `kernel.tar.gz` | Required unless `--skip-kernel` |
| `runtime` | `runtime.tar.gz` | Required |
| `apps` | `apps.tar.gz` | Required |
| `provenance` | `provenance.tar.gz` | Optional/reserved |

The Android asset is fixed to:

- archive SHA-256: `349ac9602573137d0ca50eb0564a6489038994d062adf4d1fba81b511e927dd8`
- Docker image reference: `g98/redroid-panthor-rt:13-fuxi-v14`
- Docker image ID: `sha256:8c550caddf867f10d172d44656d9f3efacbc6a1635182e18648088896f1b3d8f`

The Docker export alone is **not** the complete Android v14 runtime. A full rebuild also requires the locked runtime template, including `rootfs.ext4`, `pivot-init`, the 13 APEX images, and the permitted static `local` payload.

Optional `provenance` may remain `null` when it is not selected. `base-os` keeps a pinned SHA-256 and byte size in `lock.json` without a URL: the Armbian base image is flashed to a blank board out of band, so the Release does not serve it. Every selected asset must have an HTTPS/HTTP/`file://` URL, a 64-character lowercase SHA-256, and an exact integer byte size.

## Private GitHub authentication

Authenticate without writing a token into the manifest, command line, URL, receipt, or shell history:

```sh
gh auth login
export GH_TOKEN="$(gh auth token)"
```

`GITHUB_TOKEN` is also accepted when `GH_TOKEN` is unset. The downloader sends an Authorization header only for HTTP(S), strips Authorization and Cookie headers on cross-origin redirects, refuses HTTPS-to-HTTP redirects, and never includes the token in receipts. Environment access still needs the normal private-repository permissions.

## Fetch assets

```sh
python3 fetch.py --manifest manifest.json --dest ./assets
python3 fetch.py --manifest manifest.json --dest ./assets --only android-image
python3 fetch.py --manifest manifest.json --dest ./assets --only kernel --only runtime
```

`--only` accepts a role or an exact asset name and may be repeated. `--dest` selects the standalone downloader cache. The bootstrap command maintains its own cache under `/var/lib/g98-repro/assets`; a standalone `--dest` does not redirect that cache.

Downloads use `NAME.part`. A valid HTTP 206 response with a matching `Content-Range` resumes the partial file; other responses safely restart it. Only a complete file that passes byte size, SHA-256, and private-material checks is promoted with atomic `os.replace`. Existing valid final files are reused; an existing invalid or unexpected final file is not silently overwritten.

For offline use, point asset URLs at `file:///path/to/NAME`. File inputs do not support append resume, but use the same verification and atomic final promotion.

The fetch stage can reuse a local content-addressed cache on a slow link: export `G98_REPRO_ASSET_CACHE=/path/to/assets` and the bootstrap copies any missing recorded file in before running the downloader. Every hash is still verified against the manifest, and the cache lives outside the installation state root so it never counts as installation data.

## Real ARM64 installation

Prerequisites: a new ARM64 Debian/Ubuntu/Armbian target, root access, working network and storage, Python 3, Bash, and the completed manifest. The runtime stage uses apt to install required tools, including Docker, OpenSSL, networking, kernel-module, filesystem, and CA utilities.

```sh
chmod +x bootstrap.sh verify.sh
sudo ./bootstrap.sh --manifest ./manifest.json
```

The stages run in this order:

1. **preflight** — check the real-board architecture/OS, require at least 45 GiB free on `/` and 12 GiB `MemTotal`, then create or validate non-secret installation ownership state.
2. **fetch** — download and lock all assets needed by the selected mode.
3. **install-kernel** — validate and copy raw `/boot` and `/lib/modules/KREL`, then run `depmod`.
4. **install-runtime** — install the runtime tree, generate local webconsole configuration, run `systemd-modules-load` and `sysctl --system`, reload NetworkManager only if it is already active (never restart networking), reload systemd, and enable required baseline services.
5. **load-image** — run `docker load` and require the exact locked Docker image ID.
6. **provision** — create five empty instances, start containers, wait for Android boot, and install the three locked APKs.
7. **verify** — run all static and live checks.

The real resource checks run before writing `install-owner.json`, creating the asset cache, or downloading anything. They fail closed with the measured value and required threshold; malformed or missing `MemTotal` is also an error. Destdir rehearsals do not inspect host disk/RAM.

If the installed kernel release differs from `uname -r`, the bootstrap stops with **exit 75** before loading/provisioning Android. Restart the board manually at a convenient time and rerun the exact same command. There is no automatic reboot and no provisioning on the old kernel.

### Selective modes

```sh
sudo ./bootstrap.sh --manifest manifest.json --skip-kernel
sudo ./bootstrap.sh --manifest manifest.json --no-provision
sudo ./bootstrap.sh --manifest manifest.json --no-provision   # later: use --provision
sudo ./bootstrap.sh --manifest manifest.json --provision
```

`--skip-kernel` is only for a target that already runs the intended kernel; it skips kernel asset installation and the KREL comparison. `--no-provision` still performs real kernel/runtime/image changes, but creates no console token, generated identities, instance data, or containers and does not start the baseline application units. Use `--provision` with the same manifest to continue.

### Ownership and resume

`/var/lib/g98-repro/install-owner.json` contains only a schema version, random installation ID, and manifest SHA-256. `/var/lib/g98-repro/provision.json` binds owned instance records to that ID and manifest.

- With no owner record, any existing runtime/state/`wx` business data causes refusal.
- The same owner and same manifest permit an idempotent resume; local token, TLS, identities, sensor seeds, and completed rootfs copies are preserved.
- A changed manifest, mismatched owner, missing provision record for existing data, partial unsafe state, or unexpected container causes refusal.
- The scripts never convert an existing board into an owned installation and never solve refusal by deleting data. Use a genuinely clean target for a different manifest.

### Rebuilding an already-provisioned board

A board that was provisioned once is not clean, even after the containers are removed. The supported way to rebuild it from scratch destroys everything under these paths, so take any needed copy first:

```sh
for i in 1 2 3 4 5; do
  systemctl stop "g98-wx@$i.service"; systemctl disable "g98-wx@$i.service"
done
docker rm -f wx1 wx2 wx3 wx4 wx5 t1 || true
systemctl stop g98-wifi-ap.service
for path in /srv/redroid /srv/rootfs /srv/vmdata; do
  for _ in 1 2 3; do mountpoint -q "$path" && umount -l "$path"; done
done
rm -rf /srv/vmdata /srv/rootfs /srv/redroid /var/lib/g98-repro
mkdir -p /srv/redroid
rm -rf /run/g98-wifi /run/g98-netup-wx1.pid /run/g98-netup-wx2.pid \
       /run/g98-netup-wx3.pid /run/g98-netup-wx4.pid /run/g98-netup-wx5.pid
rm -f /etc/g98/cloudphone.token /etc/g98/tls/console.key /etc/g98/tls/console.crt
rm -rf /root/webconsole
rm -f /etc/systemd/system/g98-wx@.service
systemctl daemon-reload
systemctl reset-failed
```

Each removal is load-bearing:

- `/srv/redroid`, `/srv/rootfs`, and `/srv/vmdata` must be unmounted before deletion; a container overlay can leave `/srv/redroid` busy and make every later copy fail.
- `/root/webconsole` must be removed as a whole directory. Deleting only the files the bootstrap regenerates leaves the previous console TLS material behind, and verification rejects a restored console key and certificate.
- `/run/g98-wifi` holds the host access-point config generated from the previous instances' `g98-wifi.prop` files. It is regenerated on the next `g98-wifi-ap.service` start, so leaving it in place makes all five instances broadcast SSIDs that no longer match their stored credentials.
- The instance unit template, the console token, and the console TLS pair are created by the bootstrap and must not survive into the new installation.

Then rerun the same command:

```sh
sudo ./bootstrap.sh --manifest ./manifest.json
```

The bootstrap restarts `g98-wifi-ap.service` after provisioning and re-attaches each instance until its default network reports `WIFI` with `VALIDATED`; the stage fails instead of leaving an instance without connectivity. Use `systemd-run --unit=rebuild --collect --property=KillMode=none` with `script -f` when the rebuild must survive an SSH disconnect.

## Isolated destdir rehearsal

```sh
./bootstrap.sh --manifest manifest.json --destdir "$PWD/rehearsal-root"
./verify.sh --manifest manifest.json --destdir "$PWD/rehearsal-root"
```

A rehearsal writes only beneath the chosen root (which cannot be `/`): raw boot/modules, runtime files, generated local configuration, five rootfs/data instances, and JSON installation records. It performs **no** host apt, `depmod`, modules-load, sysctl, NetworkManager/systemctl, Docker, reboot, or live Android operation. Image loading and application installation are recorded as staged plans instead.

This mode validates archive structure/hashes, generated configuration, rootfs copies, APEX lists/hashes, local-secret shape, and application plans. It cannot prove that systemd, Docker, Android networking, package versions, or read-only mounts work on hardware. Windows rehearsals skip only POSIX mode-bit assertions that Windows cannot represent; Linux installation and verification still require secret modes `0600`.

## Generated target-local state

A full provision creates fresh local material rather than restoring golden secrets:

- `/etc/g98/cloudphone.token` and `/etc/g98/tls/console.key` / `console.crt`
- `/srv/redroid/wx-identities.conf` with five initial unique generated identities
- one distinct `local/tmp/g98-sensors-seed.txt` per instance
- `/root/webconsole/boards.json` containing only the loopback `g98-local` board
- `/root/webconsole/env` containing exactly `G98_BOARD_ID` and `G98_DEVICES`

The webconsole service uses `--no-tls`; golden `env`, `boards.json`, certificate, and key files are forbidden in the runtime archive. The initial local values are retained on resume, not rotated.

Only `pivot-init` and the permitted `boot-data/local/**` payload are copied into Android data. `image_locked.properties`, `rootfs.properties`, and `verification.txt` remain metadata; the zero-byte image marker is installed at `/srv/redroid/wxN.image_locked`. No golden Wi-Fi/modem properties, persona data, account preferences, or sensor seed is copied.

The template/archive boundary rejects `local/tmp/g98-wifi.prop` and `vendor/radio/modem.prop`. On a real board, the locked `wx-start.sh` generates them locally; verification then requires regular files with every Wi-Fi (`brand`, `ssid`, `psk`, `bssid`, `band`, `channel`, `width`, `txpower`, `rssi`, `neighbors`) and modem (`iccid`, `imsi`, `imei`, `msisdn`, `mccmnc`, `oplong`, `opshort`, `spn`) field present and nonempty. Destdir rehearsals continue to forbid both generated files. Verification errors name only paths/fields and never print property values.

## Application lock

The apps archive must contain exactly root `SHA256SUMS` and:

| APK | Package | Version | Code | min/target SDK |
| --- | --- | --- | --- | --- |
| `wechat879.apk` | `com.tencent.mm` | `8.0.79` | `3200` | `24/34` |
| `workphone-agent.apk` | `com.salespartner.workphone.agent` | `1.15.13-rt-m5` | `2000041` | `33/33` |
| `workphone-probe.apk` | `com.salespartner.workphone.wechatprobe` | `1.11.17-rt-m5-probe` | `2000038` | `33/33` |

After each container reports `sys.boot_completed=1`, each APK is copied through that instance's host `local/tmp`, installed with `pm install -r -g`, and the temporary host copy is removed. Success is recorded only after the package manager returns `Success`. The verifier checks all package/version/SDK values and rejects effective login state or substantive chat/account artifacts; an empty system-created preferences directory alone is not treated as login data.

## Standalone verification

```sh
sudo ./verify.sh --manifest manifest.json
sudo ./verify.sh --manifest manifest.json --skip-kernel
sudo ./verify.sh --manifest manifest.json --no-provision
```

Live full verification checks the Docker image ID, running `wx1..wx5` containers, enabled/active baseline units, and `g98-wx@N` enabled for every instance. When `g98-wxN-ap-recovery.service` or `g98-wxN-rescan.timer` is installed, it must also be enabled and active. Android checks cover running KREL, loop-backed read-only root, exactly the locked set of 13 loop-backed read-only APEX mounts, default route/global IPv4, `Active default network` plus `WIFI`/`VALIDATED`, domestic DNS through `223.5.5.5`, public connectivity, package versions/SDKs, and clean authentication state. External commands and Android DNS/connectivity probes have bounded timeouts. `--no-provision` stops after image/runtime/kernel/webconsole checks and intentionally has no containers to inspect.

## Archive contracts

Kernel, runtime, template, and apps archives contain files at the archive root, not an extra top-level directory. Every archive has a root `SHA256SUMS` covering every regular file except itself; kernel/runtime also have `FILES.manifest`. Kernel/runtime relative symlinks are accepted only when they cannot escape the extraction root. Template/apps links and special files are forbidden.

The kernel archive supplies raw `boot/*`, exactly one `lib/modules/KREL`, and `source/g98-linux.diff`, `.config`, and `source-commit`. The runtime supplies the actual root/etc/usr/srv payload, including `srv/redroid/wx-start.sh` and required systemd units. The template whitelist includes the actual five HAL files (including `android.hardware.thermal@2.0-service.mock`), three static tmp files, empty `.sysmeta/empty_hwsim`, and exactly 13 named APEX images whose block counts and hashes match `images.list`.

All five archives use gzip: `tar --sort=name --mtime` with a fixed epoch and numeric owners, piped into `gzip -n`, so a rebuild embeds neither the current time nor the exporting user. The Android runtime template keeps its sparse ext4 extents through `tar --sparse`, and it is a gzip stream so a board without a `zstd` binary can still unpack it.

The post-export secret scan is scope-aware. Every text file is scanned for PEM private-key bodies, JWTs, credential URLs, and hard-coded credential assignments. Binary payloads — the Android image, ELF binaries, and the ext4 template — are scanned only for real PEM private-key bodies, because an arbitrary byte run in a compiled file can otherwise look like an assignment. Site-specific Wi-Fi identities in `g98-wifi-attach.sh` are emptied in the exported copy and recorded in `provenance/sanitized.txt`; the live host keeps its own values.

## Tests

```sh
python3 test_repro.py
bash -n bootstrap.sh
bash -n verify.sh
```

The 33 offline bootstrap tests cover SHA/size mismatch, traversal, private-key/name rejection, observed atomic replacement, HTTP resume, selectors/token receipt hygiene, manifest locks, archive validation, host-command isolation, complete destdir provisioning, same-owner resume, reboot-exit contract, manifest-change refusal, unowned-data refusal, real disk/RAM thresholds and parser boundaries, generated-property secrecy, snapshot exclusions for the site identity table, and fully mocked live unit/WIFI/DNS/public-connectivity checks. Host package, service, Docker, reboot, and TLS operations are replaced with explicit test doubles; fixtures contain no real credentials or board data.

The 18 offline exporter tests cover kernel/runtime/template archive layout, deterministic mtime and owner handling, sparse ext4 packing, the three-APK contract, site Wi-Fi redaction and its drift failure, the credential-assignment detector against self-named placeholders and function calls, binary-versus-text scan scope, and manifest generation against `SHA256SUMS`.

A green Windows/Linux rehearsal is not a substitute for the final live verification on the G98 board.
