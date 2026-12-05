# Working ONVIF PTZ (pan + tilt) — binary patches to `yy_cam`

> **TL;DR.** On this firmware the ONVIF PTZ handlers are **non-functional stubs**
> (`onvif_ContinuousMove` literally prints `todo : add continuous move code...`,
> `ds_ptz_control` is `return 0`). GetNodes/GetConfigurationOptions also come up
> wrong because the ONVIF local-IP getter reads an empty station config. This doc
> turns ONVIF PTZ into a **working 2-axis ContinuousMove that physically drives the
> motor** — enough for Frigate/any ONVIF client to pan & tilt — via a handful of
> binary patches to `yy_cam`. Two of the fixes are **vendor bugs** (wrong IP getter;
> a copy-paste bug that made tilt impossible). There is **no zoom motor** (fixed
> focus), so zoom is cosmetic only.

Tested on: LSC 3225722, **AK3918AV130_B**, YYOS / TuyaOS 6.3.0, Linux 4.4.302.

- Pristine `/appfs/bin/yy_cam` md5 `c77fdbe0da967f1f834c40a9ca0a2de9`.
- Patched `yy_cam` md5 `cb0d5b0ef60501a8535601a0ffbc026a`.
- Generator: [`../tools/patch_all.py`](../tools/patch_all.py) — applies every patch to
  a pristine copy: `python3 patch_all.py /appfs/bin/yy_cam yy_cam.full`.

---

## Why stock ONVIF PTZ doesn't move

The only code path that actually reaches the motor is:

```
yy_ptz_set_move_onoff(channel=2, onoff, &dir)      @0x26a080
  → flag ctx[2*0x270+0x7c] = onoff ; ctx[0x570] = dir
  → thread Y_PTZ_MOVE_TH (yy_ptz_move_th @0x2694d4, polls the flags)
  → channel-2 callback (yy_ptz_manual_move_start)   @0x0026b154
  → yy_ptz_motor_move @0x270b28  (switch dir 0..7)
  → ioctl(/dev/tymotor, 0x401c0c02, {dir, pan_speed, tilt_speed})
```

But `onvif_ContinuousMove`/`onvif_PTZ_Stop` never call it — they are stubs. And even
the ONVIF *description* is broken: `yy_onvif_manager_get_local_ip` uses the
net-manager **station** getter (empty on a locally-run unit) → "Invalid IPv4
Address" → the PTZ configuration is never attached to the profile.

Tuya direction encoding (clockwise): `0`=Up `1`=Up-Right `2`=Right `3`=Down-Right
`4`=Down `5`=Down-Left `6`=Left `7`=Up-Right. `/dev/tymotor` ioctl struct =
`{cmd/dir(0..7), pan_speed, tilt_speed}`; `dir 0xc` = tilt calibration (boot
self-test), distinct from a directional move.

---

## ARM encoding notes (ARMv5TE, little-endian)

EXEC is **non-PIE**: `.text`/`.rodata` `file_offset = vaddr − 0x10000`,
`.data` `vaddr − 0x20000`. Always re-verify an offset by byte search.

| op | encoding |
|---|---|
| `bl t` | `0xEB000000 \| (((t-(pc+8))>>2) & 0xFFFFFF)` |
| `b t`  | `0xEA…` |
| `ldr rX,[pc,#imm]` | loads the **word** at `pc+8+imm` |
| `add rX,pc,#imm` (ADR) | computes the **address** `pc+8+imm` (not a load!) |
| floats | `-1.0=0xBF800000`, `+1.0=0x3F800000`, `0.5=0x3F000000` |

> Gotcha that caused a SIGSEGV: loading a table with `ldr r2,[pc,#imm]` gives the
> table's *contents*, not its address — use `add r2,pc,#imm` (ADR).

---

## The patches (7 groups — see `patch_all.py` for exact words)

1. **ONVIF local-IP getter** @`0x230eb4` (vendor bug): call `yy_net_get_ip("wlan0")`
   (ioctl) instead of the empty station getter. Also fixes `GetStreamUri`.
2. **RTSP asserts** @`0x2568e0`/`0x256944`: on `yy_rb_hook_open` failure (VI/audio
   not ready yet, e.g. an early DESCRIBE from Frigate) `return 0` instead of
   `__assert → abort`, so the process no longer dies on a startup race.
3. **PTZ init gate** @`0x239e2c`: `bne → b` to force `onvif_init_ptz_by_param`.
4. **`parse_PTZSpeed` tilt bug** @`0x2479b4`/`0x247a28` (vendor bug — *the* fix for
   tilt): both `xml_attr_get` calls read attribute `"x"` (copy-paste), so `velY`
   always equalled `velX` and tilt could never move. Repoint the literal slot from
   `&"Zoom"` to `&"y"` and change the `velY` load offset `0x68 → 0x6c`.
5. **Velocity ranges** (code cave): ContinuousMove rejects (`-27 "Invalid Postion"`)
   when speed is outside `[node+0x100..0x114]`, which were `0.0`. Redirect the
   `pop {r4-r8,pc}` at the end of `onvif_init_ptz_by_param` (`e8bd81f0 → eaffff88`)
   into the dead `onvif_init_ptz@0x2399b4` cave, which writes `-1.0/+1.0` into the 6
   fields then runs the original `pop`.
6. **Rewrite `onvif_ContinuousMove`** @`0x243218` (30 words): read `velX@[r4,#0x6c]`
   and `velY@[r4,#0x70]`, map signs → `idx = px*3 + py` → `dir = table[idx]`,
   `onoff = (idx != 0)`, call `yy_ptz_set_move_onoff(2, onoff, &dir)`. Direction
   table `[0,0,4,2,1,3,6,7,5]`; table address via `add r2,pc,#32` (ADR).
7. **Rewrite `onvif_PTZ_Stop`** @`0x24356c` (11 words): `yy_ptz_set_move_onoff(2,0,&dir)`.

(+ a diagnostic convenience: `/dev/watchdog → /dev/null` at file offset `3528488`, so
a crash during bring-up can't reboot the box. Revert to the real watchdog for prod.)

**Result:** ONVIF ContinuousMove returns 200 OK **and** moves the motor on both axes
(pan and tilt), verified visually. `yy_ptz_motor_move` logs
`move direction: X, pan_speed: 2, tilt_speed: 2` to stdout.

---

## Deploy & verify

The SD harness copies `yy_cam.full` to `/tmp` and runs it. To update without
re-pushing 3.6 MB, patch the SD file **in place** over telnet with `dd`+`printf`
(small byte deltas) and keep `.bak` copies.

```sh
# on your PC
python3 tools/patch_all.py /path/to/pristine/yy_cam yy_cam.full
md5sum yy_cam.full        # expect cb0d5b0ef60501a8535601a0ffbc026a
# copy yy_cam.full to the SD card, have the harness run it instead of /appfs/bin/yy_cam
```

Check the advertised PTZ spaces with `tools/onvif_zoomcheck.py` (GetNodes +
GetConfigurationOptions). A live move test: send an ONVIF `ContinuousMove` with a
non-zero `PanTilt x`/`y` for ~3 s, then `Stop`.

---

## Hiding the (useless) zoom buttons — optional, not applied

No zoom motor exists, but ONVIF still advertises zoom spaces, so clients show inert
zoom buttons. `build_PTZNode_xml@0x251d14` emits each space according to the
capability byte **`node+4`** (set to `0xff` in `onvif_init_ptz_by_param@0x239a98`):

| bit | space | zoom? |
|----|----|----|
| 0x02 | AbsolutePanTilt | no |
| **0x04** | **AbsoluteZoom** | **yes** |
| 0x08 | RelativePanTilt | no |
| **0x10** | **RelativeZoom** | **yes** |
| 0x20 | ContinuousPanTiltVelocity | no |
| **0x40** | **ContinuousZoomVelocity** | **yes** |
| 0x80 | PanTiltSpeed | no |
| `node+5` b0 | **ZoomSpeed** | **yes** |

To drop zoom entirely: patch the immediate `0xff → 0xab` (clears 0x04|0x10|0x40) in
`onvif_init_ptz_by_param`, and neutralise the `orr node+5,#1` (ZoomSpeed). Both
GetNodes and GetConfigurationOptions read these bits, so one change covers both.
Re-verify with `onvif_zoomcheck.py` that zoom spaces are gone and pan/tilt remain.
Left unapplied here: purely cosmetic, not worth risking a working PTZ.
