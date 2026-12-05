# Boot-loop recovery — the 16-char RTSP password crash

> **TL;DR — the scoop.** On this firmware a camera whose RTSP/ONVIF password is
> **exactly 16 characters** boot-loops forever. `yy_cam` copies the password into a
> **16-byte stack buffer with `strcpy` and no length check**; 16 chars leave no room
> for the NUL terminator, a second `strcpy` then runs off the stack, the **`Y_RTSP`
> thread segfaults**, `yy_cam` dies, and the hardware watchdog it had armed reboots
> the box ~5–8 s later. Net effect: a silent reboot every ~25 s.
> **The fix is trivial and needs no binary patch, no DB edit and no app: set the
> RTSP/ONVIF password to ≤ 15 characters in `/config/param.conf`.**

This covers a case the main README does not: a camera **stuck in a reboot loop**
(often after a failed/interrupted pairing or OTA, which is when a 16-char password
tends to get written). The README's SD-root recipe assumes the camera boots far
enough for `yy_cam` to bring WiFi up so you can `telnet` after ~40 s. On a looping
unit `yy_cam` dies first, **WiFi never comes up, you never get an IP**, and the
standard recipe can't reach it.

Two capabilities make recovery possible regardless:

1. **Bring WiFi up ourselves, without `yy_cam`** → a stable root shell on a unit that
   otherwise reboots every ~25 s (§3), so you can apply the fix (§2).
2. **Decrypt the on-device Tuya KV DB** → pull `device_id` + `local_key` (and the
   stored WiFi creds) off a unit you can't pair (§4), enabling fully-local control
   with no cloud.

> Tested on: LSC 3225722, **AK3918AV130_B**, YYOS / TuyaOS 6.3.0, Linux 4.4.302,
> WiFi = USB **AltoBeam atbm6132c** combo chip. Factory default had RTSP + ONVIF
> already enabled and a 16-char password — i.e. this unit shipped primed to loop
> the moment the RTSP server thread started.

---

## 1. Symptom & root cause (confirmed)

**Symptom:** PTZ motor re-homes endlessly, blue LED, **~25 s cycle**, unresponsive to
the physical reset button. No kernel panic on serial, no `upgrade timeout! reboot`,
no `firmware_key … Reset Factory` — it just loops silently.

Earlier hypotheses (empty station config / "offline reconnect cycle timer", and a
Bluetooth theory from `NM_BT`/`bt conf` prints seen just before each crash) turned
out to be **wrong** — those prints were a concurrent thread, coincidental in timing.
The real cause was pinned down by catching the kernel fatal signal.

### Decisive diagnostic method

1. **Divert `yy_cam`'s internal watchdog to `/dev/null`.** Binary-patch the string
   `/dev/watchdog` → `/dev/null\0\0\0\0` (file offset **3528488** on this build; always
   re-find it by byte search, see Appendix B). Now when `yy_cam` dies it never armed
   the HW watchdog, so **the box does not reboot** — you keep the shell and the logs
   instead of losing the machine every 25 s.
   → Result: `yy_cam` **still dies** (`exit 139` = SIGSEGV) at ~20–22 s, but the box
   survives. Proof the reboot was only a *side effect* of the armed watchdog.

2. **Enable kernel fatal-signal logging:** `echo 1 > /proc/sys/kernel/print-fatal-signals`.
   The kernel then prints the faulting PC and, crucially, the **thread name**:

   ```
   potentially unexpected fatal signal 11.
   CPU: 0 PID: 5016 Comm: Y_RTSP
   pc : [<b6a0e9dc>] (libc)   lr : [<0025519c>] (yy_cam)
   r1: b43e7ff0  r2: b43e7fff      <- strcpy walking up to page boundary b43e8000
   ```

   `Comm: Y_RTSP` → the crash is in the **RTSP server thread**, nothing to do with
   Bluetooth.

### The exact bug (fcn @ `0x00255178` in `/appfs/bin/yy_cam`, thread `Y_RTSP`)

```asm
0x00255118  sub r3, fp, 0x2c      ; buf = 16-byte local
0x0025511c  mov r2, 0x10
0x00255128  bl  memset            ; memset(buf, 0, 16)
0x00255134  add r2, r3, 0x48      ; password from config (global + 0x48)
0x00255144  bl  strcpy            ; strcpy(buf, password)   <-- 16 chars => NO NUL fits in 16 bytes
0x00255198  bl  strcpy            ; strcpy(dst, buf)        <-- reads past buf => SIGSEGV (runs off stack)
```

The flashed password was `0000azertyAzerty` — **exactly 16 characters**. `memset`
zeroes 16 bytes; `strcpy` of 16 chars fills all 16 with no terminator; the next
`strcpy` reading `buf` runs past it, up the stack, until it hits an unmapped page →
**`Y_RTSP` SIGSEGV** → `yy_cam` exits → HW watchdog reboots the box → **loop**.

Any password of length **≥ 16** triggers it (16 is simply the smallest that removes
the terminator). **≤ 15 is safe.**

---

## 2. The fix (trivial — no binary patch, no DB edit, no app)

Set the RTSP/ONVIF password to **≤ 15 characters** in `/config/param.conf`
(an INI-format file on the writable jffs2 `config` partition, read by `yy_conf`):

```ini
[rtsp]
rtsp_password  = YOUR_SHORT_PASS    ; <= 15 chars !
rtsp_on_off    = 1
[onvif]
onvif_password = YOUR_SHORT_PASS    ; <= 15 chars !
onvif_on_off   = 1
```

On this firmware `rtsp_on_off` and `onvif_on_off` are **already `1` at factory** — RTSP
and ONVIF are on by default. Only the password *length* was breaking everything.

### Applying it on a looping unit

You need a root shell to edit `/config/param.conf`, and a looping unit gives you no
network. The minimal path uses the SD-card debug hook (`mode=debug` → your `hack.sh`
runs at boot as root, before/instead of the normal startup) to **patch the file and
reboot — no WiFi, no telnet required**:

```sh
#!/bin/sh
# /mnt/sdcard/hack.sh — one-shot: shorten the RTSP/ONVIF password, then reboot normally.
P=/config/param.conf
# keep a backup once
[ -f $P.orig ] || cp $P $P.orig
sed -i 's/^\(rtsp_password[[:space:]]*=\).*/\1 YOUR_SHORT_PASS/;  \
        s/^\(onvif_password[[:space:]]*=\).*/\1 YOUR_SHORT_PASS/' $P
sync
# remove the debug hook so next boot is normal, then reboot
# (or just power-cycle after removing yy_debug.ini from the SD card)
reboot
```

After reboot, `yy_cam` starts, the `Y_RTSP` thread no longer crashes, and the camera
comes up stable with RTSP on `8554` and ONVIF on UDP `3702`. If you can't yet confirm
the exact key spelling/spacing in `param.conf`, get the shell first (§3) and inspect
it.

> Verified on the test unit: `yy_cam` stable (no more SIGSEGV), RTSP
> `rtsp://admin:<pass>@<ip>:8554/stream0` serving **H.264 ~2K (2304×1296) + PCMU audio**
> (RTSP realm `Tuya RTSP Server`, user `admin`), ONVIF WS-Discovery answering on UDP
> 3702. `stream1` is a lower-res sub-stream.

---

## 3. Stable root shell WITHOUT `yy_cam`

When you'd rather diagnose, inspect `param.conf`, or dump the DB (§4) than blindly
patch-and-reboot: keep `mode=debug` so your `hack.sh` runs instead of the normal
startup, and **do not hand off to `yy_cam`**. Power and load the WiFi chip yourself
and run `wpa_supplicant` + `udhcpc`. No `yy_cam` ⇒ no crash ⇒ no watchdog reboot ⇒ the
unit stays up indefinitely on your shell.

Two gotchas that cost the most time:

- **WiFi power is a GPIO, active-low.** On this unit it's **GPIO 10, polarity 0**
  (enable = drive the line **low**). Do **not** brute-force-sweep GPIOs looking for it:
  a blind sweep hit a line wired to **SoC reset** and *rebooted the camera*. Use the
  known-good `GPIO 10 = 0`.
- **Don't run your own `watchdog` feeder** holding `/dev/watchdog` — it's exclusive;
  grab it and a later `yy_cam` can't (`open /dev/watchdog failed!`). A pure shell
  doesn't need to feed it at all.

`hack.sh` core (WiFi bring-up, no `yy_cam`):

```sh
export LD_LIBRARY_PATH=/appfs/lib:$LD_LIBRARY_PATH
export PATH=/appfs/bin:/bin:/sbin:/usr/bin:/usr/sbin:$PATH

# root shell via tmpfs shadow (password: whatever hash you put here)
mkdir -p /tmp/etc
echo 'root:$1$hack$26ZSPRIJi4E4euNXpW7mr1:10933:0:99999:7:::' > /tmp/etc/shadow
mount --bind /tmp/etc/shadow /etc/shadow

# resilient telnet
( while true; do /mnt/sdcard/busybox telnetd -F -l /bin/sh -p 23; sleep 2; done ) &

# WiFi: power GPIO 10 LOW (active-low), then load the combo driver
echo 10 > /sys/class/gpio/export
echo out > /sys/class/gpio/gpio10/direction
echo 0  > /sys/class/gpio/gpio10/value          # 0 = enabled
insmod /appfs/drivers/atbm6132c.ko wifi_bt_comb=1

# wait for wlan0, associate, DHCP
n=0; while [ ! -e /sys/class/net/wlan0 ] && [ $n -lt 15 ]; do sleep 1; n=$((n+1)); done
ifconfig wlan0 up
cp /mnt/sdcard/wpa_supplicant.conf /tmp/wpa.conf
wpa_supplicant -Dnl80211 -i wlan0 -c /tmp/wpa.conf -B
udhcpc -i wlan0 -b
```

`/mnt/sdcard/wpa_supplicant.conf` is an ordinary file with **your** SSID/PSK:

```
ctrl_interface=/var/run/wpa_supplicant
network={ ssid="YOUR_SSID" psk="YOUR_PASSWORD" }
```

Result: `wlan0` gets a DHCP lease and `telnetd` is reachable there — a stable `root`
shell on a unit that otherwise reboots every 25 s. From here you can `cat`/`sed`
`/config/param.conf` (§2), back up the flash (Appendix A), or dump the DB (§4).

### Gotcha: the `reboot` bind-mount ELOOP trap

An earlier `hack.sh` tried to neutralise reboots with
`mount --bind /tmp/noop /sbin/reboot`. Here `/sbin/reboot` is a symlink to
`/bin/busybox`, so the bind resolves onto **busybox itself** → every command dies with
*"Too many levels of symbolic links"*. Don't bind-mount over `reboot` — you don't need
to, since not starting `yy_cam` already stops the loop.

---

## 4. Extract `device_id` + `local_key` offline (decrypt the Tuya KV DB)

On a looping unit you can't pair, so you can't read `local_key` from the cloud. But
it's already on the device, encrypted, in the KV DB. With the shell from §3:

```
/config/tuya/tuya_user.db     # the encrypted KV records
/config/tuya/tuya_enckey.db   # the wrapped key material
```

**Key derivation** (from `tuya_enckey.db`): take the 16-byte key, **swap the two
8-byte halves**, then **swap adjacent bytes** (`b[0]<->b[1]`, `b[2]<->b[3]`, …). That
yields the **AES-128-ECB** key for the records.

**Record format in `tuya_user.db`:**

| field        | offset | size     | notes                    |
|--------------|--------|----------|--------------------------|
| record count | 24     | u32      | header                   |
| first record | 28     | —        | records are 56 bytes each|
| `active`     | +0     | u32      |                          |
| `name`       | +4     | 33 bytes | NUL-padded key name      |
| `off`        | +44    | u32      | offset of the value blob |
| `len`        | +48    | u16      | length of the value blob |

Each value blob is AES-128-ECB(key) of a JSON string. Useful records:

- **`gw_di`** → `{"id":"<device_id>", … "pk":"<product_key>"}`
- **`gw_ai`** → `{… "lckey":"<local_key>" (16 chars), "region":"EU", <cloud endpoints>}`
- **`gw_wsm`** → stored WiFi: `ssid`/`passwd` are **base64** inside the JSON
  (`wfb64:1`), plus `stat`, `nc_tp`, `region`, `token`.

Minimal decoder (dump the two `.db` files to your PC first; run with `python3 -I`,
treat the dumped DB as untrusted data):

```python
import struct
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

raw_key = open("tuya_enckey.db","rb").read()[:16]
k = raw_key[8:] + raw_key[:8]                                   # swap halves
k = bytes(b for i in range(0,16,2) for b in (k[i+1], k[i]))     # swap adjacent

db  = open("tuya_user.db","rb").read()
cnt = struct.unpack_from("<I", db, 24)[0]
dec = Cipher(algorithms.AES(k), modes.ECB()).decryptor()
for i in range(cnt):
    o = 28 + i*56
    name = db[o+4:o+37].split(b"\0")[0].decode()
    off, ln = struct.unpack_from("<I", db, o+44)[0], struct.unpack_from("<H", db, o+48)[0]
    blob = db[off:off+ln]
    pt = (dec.update(blob) if len(blob) % 16 == 0 else b"").rstrip(b"\0")
    print(name, pt[:200])
```

With `device_id` + `local_key` you can drive the camera **fully locally** (tinytuya
LAN, or the repo's `tools/` RTSP/ONVIF/PTZ) with no cloud account.

> ⚠️ **Do not run the stock `/appfs/bin/yy_cam` while the unit has no network.** With
> no connection it enters net-config and **rewrites `gw_wsm`**, wiping the stored
> creds (`nc_tp=2, stat=0, ssid/passwd=null`; DB shrinks ~41804→30412 B on this unit).
> Dump the DB *before* letting a networkless `yy_cam` run. If you keep your own WiFi
> (§3) up, `yy_cam` sees a connection and leaves the DB alone.

---

## 5. (Optional) autonomous local boot without touching the DB

Once the password is fixed (§2) the camera boots normally on its own. If instead you
want a self-contained SD harness that brings up **your** WiFi and launches `yy_cam`
without depending on the device's saved pairing state, the pattern that proved robust:

1. `telnetd` root (permanent rescue access).
2. load the camera drivers (`ak_*`, `sensor_sc1346`, `ak_venc_*`, `ty_driver`, …).
3. bring up **your** WiFi (as in §3) so `yy_cam` sees a link and won't rewrite `gw_wsm`.
4. **mute the status beeps** (optional): bind-mount a 0.3 s silent WAV over
   `beep_A/beep_B/dingd/dingd_hang_up/not_auth.wav` in `/appfs/resource/audio/`
   (squashfs is read-only, but a bind-mount shadows each file). Leave `beep_siren.wav`
   intact if you still want the alarm.
5. launch `yy_cam`. During bring-up you can divert its watchdog to `/dev/null` (as in
   §1) so a crash can't loop the box; switch back to the real watchdog once you trust
   long-term stability.

### Why a DB-only "fix" (`nc_tp`) is fragile — net-config state machine

For reference, from a broad disassembly (`radare2 aaa`): `gw_wsm` holds `nc_tp` @ off 0
and `stat` @ off 0x68. `tuya_wifi_connect_init` (@ `0x116bec`) only connects the saved
WiFi when **`nc_tp ∈ {3,6,12}`**; `tuya_wifi_netcfg_finish_proc` (@ `0x11c8bc`) sets
`nc_tp = 12` if `stat == 4` (activated) else `9`. So **`nc_tp = 9` = "paired but
activation never finished"** — exactly what a crash *during* activation leaves behind.
You can force `nc_tp = 12` in the DB, but a networkless `yy_cam` can rewrite it back
(see §4 warning), which is why the WiFi-harness approach is more robust than a DB edit.

---

## Appendix A — flash layout (SPI-NOR 8 MiB, this unit)

| mtd | name    | size   | fs        |
|-----|---------|--------|-----------|
| 0   | uboot   | 256 K  | —         |
| 1   | kernel  | 1536 K | —         |
| 2   | rootfs  | 1344 K | squashfs  |
| 3   | appfs   | 4672 K | squashfs  |
| 4   | config  | 256 K  | jffs2     |
| 5   | factory | 128 K  | —         |

Back these up first (`dd if=/dev/mtdblockN of=/mnt/sdcard/mtdN.bin`) — `config` (mtd4,
jffs2) holds `param.conf` (the RTSP/ONVIF user + the password you're fixing), and
`factory` (mtd5) holds per-unit calibration you do **not** want to lose.

## Appendix B — binary offsets in `yy_cam` (watch out)

The ELF maps `.rodata` with a vaddr→file delta of **0x10000**, but `.text` with a delta
of **0xFE00** (512 bytes less). Subtracting a fixed `0x10000` for a `.text` address
gives the wrong file offset — this silently broke three earlier patch attempts.
**Always** re-derive an offset by byte-searching the file (`grep -abo`, a short Python
scan) or `r2 ?P`, never by fixed subtraction.

- `/dev/watchdog` string (for the `/dev/null` diagnostic patch): file offset **3528488**
  on this build (md5 `c77fdbe0…`). Re-verify by byte search before writing.
- RTSP-password overflow site: fcn @ `0x255178`, `memset`/`strcpy` @ `0x255118` / `0x255144`.
