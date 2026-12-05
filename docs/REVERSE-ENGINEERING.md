# `yy_cam` reverse-engineering notes (Anyka AK3918AV130_B / YYOS, TuyaOS 6.3.0)

A dump of everything useful found while reversing the one big userspace app,
`/appfs/bin/yy_cam` (Tuya cloud + video pipeline + ONVIF + RTSP + PTZ). Addresses are
from the unit below; **always re-verify by byte search on your own binary** — a
different firmware build shifts everything.

- Unit: LSC 3225722, **AK3918AV130_B**, ARM926EJ-S (ARMv5TEJ, EABI5), Linux 4.4.302,
  uClibc, 8 MiB SPI-NOR. WiFi = USB AltoBeam **atbm6132c** combo chip.
- `yy_cam` pristine md5 `c77fdbe0da967f1f834c40a9ca0a2de9`
  (~3.6 MB, stripped-ish, lots of `yy_log_print` format strings = great landmarks).
- Tooling: Ghidra 12.2 headless (project `yycam`), some radare2 (`aaa`). The
  `yy_log_print(level, tag, file, func, line, fmt, …)` calls embed **source file +
  function name + line number** as `DAT_*` strings — the single most useful thing for
  naming functions.

---

## 1. Binary layout & ARM gotchas

**EXEC, non-PIE.** vaddr → file offset:

| segment | delta (`file = vaddr − delta`) |
|---|---|
| `.text` / `.rodata` | **0x10000** |
| `.data` | **0x20000** |
| `.bss` (e.g. `0x4010d4`, `0x401118`) | not file-backed |

> One earlier context saw a `.text` delta of `0xFE00` on a different build — never
> assume, re-derive each offset with `grep -abo`, a short Python scan, or `r2 ?P`.

ARM encodings used for patching:

| op | encoding |
|---|---|
| `bl t` | `0xEB000000 \| (((t-(pc+8))>>2) & 0xFFFFFF)` |
| `b  t` | `0xEA…` (same offset calc) |
| `ldr rX,[pc,#imm]` | loads the **word** at `pc+8+imm` |
| `add rX,pc,#imm` (ADR) | **address** `pc+8+imm` (not a load — mixing these up = SIGSEGV) |
| `ldrb r3,[r2,r0]` | `0xE7D23000` |
| floats | `-1.0=0xBF800000  +1.0=0x3F800000  0.5=0x3F000000` |

---

## 2. Boot & process model

- `init.sh` reads `/mnt/sdcard/yy_debug.ini`: `mode` (normal/debug/factory) + `start_sh`.
  `mode=debug` + `start_sh=/mnt/sdcard/hack.sh` → init runs your `hack.sh` instead of
  the stock `start.sh`. **init reboots the box if `mode` changes between two reads.**
- `/appfs/script/start.sh`: `[ -f /mnt/sdcard/yy_telnet_start ] && telnetd &`, then
  launches `yy_cam` **iff `nvram get STATUS == active`**.
- `yy_cam` is the only process doing outbound/internet (Tuya cloud, MQTT 8886). It also
  owns the WiFi chip bring-up, the video pipeline, RTSP, ONVIF and the PTZ motor.
- Kernel modules (in `/appfs/drivers/`): `ak_efuse ak_pcm ak_i2c ak_isp`,
  `sensor_sc1346` (`check_id=1`), `ak_venc_adapter ak_venc_bridge ak_npu ty_driver
  ak_saradc ak_pwm_char ak_rtc rmem_blk`, and `atbm6132c.ko wifi_bt_comb=1` for WiFi.
- **WiFi power = GPIO 10, active-low** (drive low to enable). Do NOT GPIO-sweep to find
  it — a blind sweep hit a SoC-reset line and rebooted the camera.
- **GPIO map** (`20170000.gpio`, exported by `yy_cam`): `gpio10` WiFi power (active-low);
  `gpio56` = **blue status LED** (the only output that toggles — it is what blinks);
  `gpio55` steady high; `gpio50`/`gpio71` are inputs (buttons/sensors); `9/24/25/48/49`
  other outputs (IR-cut / IR illuminator / sensor, not fully mapped). `yy_cam` owns the
  LED blink, so a one-shot `echo 0 > gpio56/value` is overwritten — stop it via DP 101
  (`basic_indicator`) instead (see FINDINGS.md → "Status LED").

---

## 3. The RTSP-password boot-loop crash (thread `Y_RTSP`)

Function @ `0x00255178`. A 16-byte stack buffer, `memset(buf,0,16)` @ `0x255118`,
`strcpy(buf, password)` @ `0x255144` (password at `global+0x48`), then a later
`strcpy` reading `buf` @ `0x255198`. A **16-char** password leaves no NUL → the read
runs off the stack to an unmapped page → SIGSEGV → `yy_cam` exits → HW watchdog
reboots. **Fix: password ≤ 15 chars** (see `BOOTLOOP-RECOVERY.md`). Diagnose with
`/dev/watchdog`→`/dev/null` (file offset `3528488` here) + `print-fatal-signals`.

---

## 4. ONVIF stack

- Ports: ONVIF **5000** (`/onvif/device_service`, `/onvif/ptz_service`), WS-Discovery
  **UDP 3702**. Auth = WS-Security UsernameToken **PasswordDigest**.
- SOAP dispatch: `soap_strcmp` on the action, into `soap_<Action>` handlers, each
  calling a `build_<Action>_rly_xml` builder. The response envelope prelude string is
  at `0x0039cab0`.
- **Local-IP getter bug** — `yy_onvif_manager_get_local_ip` @ `0x230ea4`
  (called by `onvif_CreateProfile` @ `0x24a834`): uses the net-manager **station**
  getter (`yy_net_wifi_station_get_ip`), empty on a locally-run unit → "Invalid IPv4
  Address" → PTZConfiguration never attaches. Patch it to `yy_net_get_ip("wlan0")`
  (ioctl `SIOCGIFADDR`). `&"wlan0"` literal at `0x00356070`.
- **Date/time over ONVIF exists:** handlers `soap_GetSystemDateAndTime` /
  `soap_SetSystemDateAndTime` are present — a possible clock-sync path from an ONVIF
  client (untested whether `SetSystemDateAndTime` actually writes the system clock on
  this build; the SD-harness/telnet `date` push is what's used in practice).

Key ONVIF builder addresses (landmarks for your own RE):

```
build_GetNodes_rly_xml        0x00252080     build_GetNode_rly_xml      0x0025216c
build_GetConfigurations_...    0x00252238     build_PTZ_GetStatus_...    0x002528d0
build_ContinuousMove_rly_xml  0x00252abc     build_PTZ_Stop_rly_xml     0x00252b34
build_AbsoluteMove_rly_xml    0x00252bac     build_RelativeMove_...     0x00252c24
build_GetPresets_rly_xml      0x00252d1c     build_GotoPreset_...       0x00252f20
build_PTZNode_xml             0x00251d14     (emits SupportedPTZSpaces per node+4 bits)
```

---

## 5. PTZ internals (the working motor path)

Stock `onvif_ContinuousMove` @ `0x243218` and `onvif_PTZ_Stop` @ `0x24356c` are
**stubs** ("todo : add continuous move code..." @ `0x24352c`; fptr → `ds_ptz_control`
= `return 0`). The **only** path that reaches the motor:

```
yy_ptz_set_move_onoff(mode=2, onoff, &dir)         @0x26a080
    mode==2: ctx[0x570] = FUN_00269e34(*dir)
             ctx[2*0x270 + 0x7c] = onoff
  → thread Y_PTZ_MOVE_TH  (yy_ptz_move_th @0x2694d4, usleep loop on the flags)
  → channel-2 move callback (yy_ptz_manual_move_start) @0x0026b154
        if ctx[0x560]==0: yy_ptz_motor_move(ctx[0x570], ctx[0x14], ctx[0x18]);
                          ctx[0x560]=1
  → yy_ptz_motor_move @0x270b28
  → ioctl(fd, 0x401c0c02, &{dir, pan_speed, tilt_speed})     // fd = *DAT_00270d58
```

`yy_ptz_motor_move(dir, p2, p3)` builds a **0x1c-byte** struct, `word0 = dir`
(default `0xd`), `word1 = p2` (pan_speed), `word2 = p3` (tilt_speed), `switch(dir)`
0..7 (else error), then `ioctl(fd, 0x401c0c02, &struct)`. Related motor symbols:
`yy_ptz_motor_move_to` `0x270d68`, `yy_ptz_motor_stop` `0x270eac`,
`yy_ptz_motor_get_pos` `0x270fa0`, `yy_ptz_motor_check_pan` `0x2711b0`,
`yy_ptz_motor_check_tilt` `0x2712ec`.

**`/dev/tymotor`** (char dev, driver `ty_driver` + `ak_pwm_char`): `ioctl` cmd
`0x401c0c02`, struct `{dir/cmd, pan_speed, tilt_speed}`. **dir encoding (Tuya,
clockwise):** `0`=Up `1`=Up-Right `2`=Right `3`=Down-Right `4`=Down `5`=Down-Left
`6`=Left `7`=Up-Left; **`0xc`=tilt calibration** (boot self-test, distinct from a
directional move); `0xd` = default/none. **Pan + tilt only — no zoom motor.**

Tuya DP equivalent (no ONVIF, no patch): **DP 119** `ptz_control` (enum "0".."7",
same encoding) + **DP 116** `ptz_stop`; `yy_cloud_tuya_dp_response_ptz_control`.

### Vendor bug that killed tilt: `parse_PTZSpeed` @ `0x24796c`

Both `xml_attr_get` calls read attribute **`"x"`** (`DAT_00247a24="x"` @ `0x349848`)
— the second should read `"y"`. So `velY` always equalled `velX` → tilt could never
be commanded. The `"PanTilt"` string is `0x34ddac`, `"Zoom"` `0x34ddb4`, and a spare
`"y"` string already exists at `0x2f566c`. Fix = repoint the literal slot
`0x247a28` from `&"Zoom"` to `&"y"` and change the `velY` `ldr` offset `0x68 → 0x6c`.

### PTZ node struct (offsets from `node` base; `onvif_init_ptz_by_param` @ `0x239a98`)

`onvif_add_ptz_node()` allocates it. `onvif_init_ptz_by_param` fills it; the gate that
calls it is forced open at `0x239e2c` (`bne→b`). Layout:

| offset | meaning |
|---|---|
| `+0x04` | **capability byte** (bitmask, set `0xff`) — which SupportedPTZSpaces `build_PTZNode_xml` emits |
| `+0x05` b0 | ZoomSpeedSpace flag (set via `orr …,#1`) |
| `+0x08`, `+0x6c` | node token / name strings (snprintf args) |
| `+0xd0..0xdc` | AbsolutePanTiltPositionSpace: URI + X[min,max] Y[min,max] |
| `+0xe0,0xe4` | AbsoluteZoomPositionSpace (zoom) |
| `+0xe8..0xf4` | RelativePanTiltTranslationSpace |
| `+0xf8,0xfc` | RelativeZoomTranslationSpace (zoom) |
| `+0x100,0x104` | **ContinuousPanTiltVelocity** pan [min,max] |
| `+0x108,0x10c` | ContinuousPanTiltVelocity tilt [min,max] |
| `+0x110,0x114` | ContinuousZoomVelocitySpace (zoom) |
| `+0x118,0x11c` | PanTiltSpeedSpace |
| `+0x120,0x124` | ZoomSpeedSpace (zoom) |
| `+0x1f0,0x1f4,0x1f8` | default speeds (`0.5` each) |
| `+0x1fc` | `5` |
| `+0x200..0x21c` | default PTZ configuration block |

**capability bits at `+0x04`:** `0x02`=AbsPanTilt `0x04`=AbsZoom `0x08`=RelPanTilt
`0x10`=RelZoom `0x20`=ContPanTiltVel `0x40`=ContZoomVel `0x80`=PanTiltSpeed; `+0x05`
b0 = ZoomSpeed. To hide zoom entirely: `+0x04` `0xff→0xab` and clear `+0x05` b0.

**ContinuousMove velocity validation** rejects (`-27 "Invalid Postion"`) when the
requested speed is outside `[+0x100..+0x114]`; the vendor left those `0.0`. The fix
writes `-1.0/+1.0` into them from a code cave (dead `onvif_init_ptz` @ `0x2399b4`,
reached by redirecting the `pop {r4-r8,pc}` @ `0x239b8c`).

### ctx (PTZ manager) offsets seen

`ctx[0x14]`=pan_speed, `ctx[0x18]`=tilt_speed, `ctx[0x560]`=move-in-progress flag,
`ctx[0x570]`=current dir, `ctx[2*0x270+0x7c]`=channel-2 onoff request flag. Channel-2
stop callback (`FUN_0026b30c`) calls `yy_ptz_motor_stop()` and resets `ctx[0x560]=0`.

Full patch recipe → `ONVIF-PTZ.md` + `tools/patch_all.py`.

---

## 6. Tuya net-config state machine (why a DB-only fix is fragile)

`gw_wsm` KV record: `nc_tp` @ off 0, `stat` @ off 0x68.
- `tuya_wifi_connect_init` @ `0x116bec`: connects the saved WiFi only when
  **`nc_tp ∈ {3,6,12}`**.
- `tuya_wifi_netcfg_finish_proc` @ `0x11c8bc`: sets `nc_tp=12` if `stat==4`
  (activated) else `9`.
- So **`nc_tp=9` = "paired but activation never finished"** — a crash during
  activation leaves this. You can force `nc_tp=12` in the DB, but a **networkless
  `yy_cam` rewrites `gw_wsm`** (→ `nc_tp=2, stat=0, creds null`; DB shrinks
  ~41804→30412 B here) and wipes it. Hence the WiFi-harness approach (bring up *your*
  WiFi so `yy_cam` sees a link and leaves the DB alone) is more robust than a DB edit.

---

## 7. Tuya KV DB (offline `device_id` + `local_key`)

`/config/tuya/tuya_user.db` (AES-128-ECB records) + `/config/tuya/tuya_enckey.db`
(wrapped key). **Key derivation:** take the 16-byte key, swap the two 8-byte halves,
then swap adjacent bytes (`b0↔b1, b2↔b3, …`). **Record = 56 bytes:** `active` u32 @+0,
`name` 33 B @+4, value `off` u32 @+44, `len` u16 @+48. Useful records: `gw_di`
(`id`, `pk`), `gw_ai` (`lckey` = local_key, `region`, endpoints), `gw_wsm` (WiFi
`ssid`/`passwd` base64 when `wfb64:1`, plus `stat`,`nc_tp`). Full decoder in
`BOOTLOOP-RECOVERY.md` §4. ⚠️ Dump the DB **before** running a networkless `yy_cam`.

---

## 8. Audio

- Mic → stream: **G711/PCMU** (SDP track1). Listening works. **PCMU cannot be muxed
  into MP4** → an NVR recording with `audio=copy` fails; re-encode to AAC.
- Speaker `/dev/pcmC0D0p` via Anyka `ak_ao_*` inside `yy_cam`, **exclusive** (parallel
  open = EPERM), no ALSA/aplay. Two-way talk is Tuya-P2P only. Siren/alarm WAVs in
  `/appfs/resource/audio/*.wav` (PCM mono 8 kHz 16-bit) played by `ty_dsp_audio_play_wav`;
  bind-mounting a silent WAV over `beep_*.wav` mutes the status beeps.

---

## 9. Flash layout (SPI-NOR 8 MiB)

| mtd | name | size | fs | notes |
|---|---|---|---|---|
| 0 | uboot | 256 K | — | locked + secure-boot; **don't write** |
| 1 | kernel | 1536 K | — | |
| 2 | rootfs | 1344 K | squashfs | |
| 3 | appfs | 4672 K | squashfs | holds `/appfs/bin/yy_cam` |
| 4 | config | 256 K | jffs2 | `param.conf`, `tuya/*.db` — writable |
| 5 | factory | 128 K | — | per-unit calibration — don't lose |

Back up with `dd if=/dev/mtdblockN of=…`. Only `/config` (mtd4) and the SD are
persistent-writable from Linux.

---

## 10. Diagnostic methodology (what actually worked)

- **Neutralise the watchdog to keep the box alive after a crash:** patch the string
  `/dev/watchdog`→`/dev/null` so `yy_cam` never arms the HW watchdog; it still dies,
  but you keep the shell + logs instead of a reboot. (`hack.sh` can instead feed the
  watchdog itself while blocking `reboot`.)
- **`echo 1 > /proc/sys/kernel/print-fatal-signals`** → kernel prints faulting PC +
  **`Comm:` thread name** (`Y_RTSP`, etc.) — pinned the RTSP crash instantly.
- **`yy_log_print` strings** carry file/func/line → name functions fast.
- **Patch the SD binary in place** over telnet with `dd`+`printf` (small byte deltas)
  rather than re-pushing 3.6 MB each iteration; keep `.bak` copies.
- **Never run the stock `yy_cam` without a network** (it wipes `gw_wsm`); keep your own
  WiFi up so it sees a link.

---

## Appendix — symbol address quick-reference (this build)

```
# crash / rtsp
Y_RTSP overflow fn        0x00255178   memset 0x255118  strcpy 0x255144 / 0x255198
yy_rtsp_start_cb assert   0x2568e0 (VI)  0x256944 (audio)

# onvif / ip
yy_onvif_manager_get_local_ip  0x230ea4    onvif_CreateProfile 0x24a834
build_PTZNode_xml              0x251d14    &"wlan0" literal    0x356070

# ptz handlers (stock stubs -> rewritten)
onvif_ContinuousMove  0x243218    onvif_PTZ_Stop 0x24356c
parse_PTZSpeed        0x24796c    ("x" 0x349848, "PanTilt" 0x34ddac, "Zoom" 0x34ddb4, "y" 0x2f566c)
onvif_init_ptz_by_param 0x239a98  init gate 0x239e2c   pop 0x239b8c   dead cave 0x2399b4

# ptz motor path
yy_ptz_set_move_onoff 0x26a080    yy_ptz_move_th 0x2694d4   ch2 move cb 0x26b154
yy_ptz_motor_move     0x270b28    (ioctl 0x401c0c02, /dev/tymotor, struct 0x1c)
yy_ptz_motor_stop     0x270eac    get_pos 0x270fa0  check_pan 0x2711b0  check_tilt 0x2712ec

# tuya netcfg
tuya_wifi_connect_init 0x116bec   tuya_wifi_netcfg_finish_proc 0x11c8bc  (gw_wsm nc_tp@0 stat@0x68)

# watchdog string (file offset)  3528488
```
