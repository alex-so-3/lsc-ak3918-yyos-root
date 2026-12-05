#!/usr/bin/env python3
# Tous les patchs yy_cam en un binaire 'yy_cam.full':
#  1) ONVIF: yy_onvif_manager_get_local_ip -> yy_net_get_ip("wlan0") (ioctl) : repare GetStreamUri + PTZ
#  2) RTSP: yy_rtsp_start_cb -> sur echec yy_rb_hook_open (VI/audio), return 0 au lieu de __assert(abort)
#     (DESCRIBE precoce de Frigate avant que VI soit pret ne tue plus le process ; le client reessaie)
#  3) watchdog "/dev/watchdog" -> "/dev/null" (pas de reboot HW pendant le PoC)
import struct, sys, hashlib
SRC = sys.argv[1] if len(sys.argv)>1 else "fwdump/appfs/bin/yy_cam"
OUT = sys.argv[2] if len(sys.argv)>2 else "yy_cam.full"
V2O = 0x10000
WLAN0_VA = 0x00356070
data = bytearray(open(SRC,"rb").read())
print("src md5:", hashlib.md5(data).hexdigest(), len(data))
assert bytes(data[WLAN0_VA-V2O:WLAN0_VA-V2O+6])==b"wlan0\x00"

word_patches = [
  # --- ONVIF getter ---
  (0x230eb4, 0xeb01f8db, 0xe1a01000, "onvif: mov r1,r0"),
  (0x230eb8, 0xe1a03000, 0xe59f00c4, "onvif: ldr r0,[pc,#196] &wlan0"),
  (0x230ebc, 0xe3530000, 0xeb020659, "onvif: bl yy_net_get_ip"),
  (0x230ec0, 0x13a03001, 0xe1a03000, "onvif: mov r3,r0"),
  (0x230ec4, 0x03a03000, 0xea00002b, "onvif: b epilogue"),
  (0x230f84, 0x00346f42, WLAN0_VA,    "onvif: literal &wlan0"),
  # --- RTSP assert VI (ligne 0xa0) : -> return 0 ---
  (0x2568e0, 0xe59f00c4, 0xe3a03000, "rtsp VI: mov r3,#0"),
  (0x2568e4, 0xebf87cc4, 0xea000027, "rtsp VI: b 0x256988 (return r3)"),
  # --- RTSP assert audio (ligne 0xa7) : -> return 0 ---
  (0x256944, 0xe59f0060, 0xe3a03000, "rtsp AU: mov r3,#0"),
  (0x256948, 0xebf87cab, 0xea00000e, "rtsp AU: b 0x256988 (return r3)"),
  # --- PTZ: forcer onvif_init_ptz_by_param (gate param_1[0xe1] ignore) ---
  (0x239e2c, 0x1a000019, 0xea000019, "ptz: bne->b (force init PTZ)"),
  # --- PTZ: BUG CONSTRUCTEUR dans parse_PTZSpeed : le 2e xml_attr_get lisait
  #     "x" au lieu de "y" (velY=velX toujours => tilt impossible). On repointe
  #     le slot literal 0x247a28 (ex-&"Zoom", inutile sans zoom) vers &"y"@0x2f566c
  #     et on change l'offset du ldr velY pour lire ce slot. ---
  (0x2479b4, 0xe59f1068, 0xe59f106c, "parse: ldr velY attr <- slot 0x247a28"),
  (0x247a28, 0x0034ddb4, 0x002f566c, 'parse: slot "Zoom"-> "y" (vrai attr tilt)'),
]
for va, old, new, label in word_patches:
    off = va - V2O
    cur = struct.unpack_from('<I', data, off)[0]
    assert cur==old, f"{label} @0x{va:x}: {cur:08x} != {old:08x}"
    struct.pack_into('<I', data, off, new)
    print(f"  OK {label:34} @0x{va:x}: {old:08x}->{new:08x}")

# --- PTZ: injecter des plages de vitesse saines dans le noeud PTZ (code-cave) ---
# onvif_ContinuousMove rejette (-27 "Invalid Postion") si la vitesse demandee
# sort de [node+0x100, node+0x104] (pan), [+0x108,+0x10c] (tilt), [+0x110,+0x114] (zoom).
# Ces champs valent 0.0 (bloc param nul) -> toute vitesse est refusee.
# onvif_init_ptz_by_param finit par 'pop {r4,r5,r6,r7,r8,pc}' @0x239b8c avec r0=node.
# On detourne ce pop vers la fonction MORTE onvif_init_ptz@0x2399b4 (cave 0xE4 o),
# qui ecrit -1.0/+1.0 dans les 6 champs puis execute le pop original.
# redirection : pop -> b 0x2399b4
(_PTZ_POP := 0x239b8c)
cur = struct.unpack_from('<I', data, _PTZ_POP - V2O)[0]
assert cur == 0xe8bd81f0, f"ptz pop @0x{_PTZ_POP:x}: {cur:08x} != e8bd81f0"
struct.pack_into('<I', data, _PTZ_POP - V2O, 0xeaffff88)  # b 0x2399b4
print(f"  OK ptz: pop->b cave              @0x{_PTZ_POP:x}: e8bd81f0->eaffff88")
# cave @0x2399b4 (onvif_init_ptz, morte)
_CAVE = 0x2399b4
cave = [
  0xe59f101c,  # ldr r1,[pc,#28]  -> -1.0 @0x2399d8
  0xe59f201c,  # ldr r2,[pc,#28]  -> +1.0 @0x2399dc
  0xe5801100,  # str r1,[r0,#0x100]  pan Xmin
  0xe5802104,  # str r2,[r0,#0x104]  pan Xmax
  0xe5801108,  # str r1,[r0,#0x108]  tilt Ymin
  0xe580210c,  # str r2,[r0,#0x10c]  tilt Ymax
  0xe5801110,  # str r1,[r0,#0x110]  zoom min
  0xe5802114,  # str r2,[r0,#0x114]  zoom max
  0xe8bd81f0,  # pop {r4,r5,r6,r7,r8,pc}
  0xbf800000,  # -1.0
  0x3f800000,  # +1.0
]
# on verifie qu'on ecrase bien du code mort (1er mot connu)
cur = struct.unpack_from('<I', data, _CAVE - V2O)[0]
assert cur == 0xe59f20d0, f"cave @0x{_CAVE:x}: {cur:08x} != e59f20d0 (onvif_init_ptz?)"
for i, w in enumerate(cave):
    struct.pack_into('<I', data, _CAVE - V2O + 4*i, w)
print(f"  OK ptz: cave range -1..+1        @0x{_CAVE:x} ({len(cave)} mots)")

# --- PTZ: cabler ONVIF ContinuousMove/Stop sur le vrai moteur ---------------
# Les handlers ONVIF du constructeur sont des STUBS ("todo : add continuous move
# code..."). Le seul chemin fonctionnel = yy_ptz_set_move_onoff(canal 2) -> thread
# Y_PTZ_MOVE_TH -> yy_ptz_motor_move -> ioctl(/dev/tymotor). On reecrit entierement
# onvif_ContinuousMove (mappe velX/velY -> direction Tuya 0..7, set_move_onoff(2,1))
# et onvif_PTZ_Stop (set_move_onoff(2,0)). Direction: 0=Haut 1=HG-droite 2=Droite
# 3=BasDroite 4=Bas 5=BasGauche 6=Gauche 7=HautGauche (encodage Tuya clockwise).
CM_ADDR = 0x243218  # onvif_ContinuousMove (reecriture complete)
CM_WORDS = [0xe92d4070,0xe1a04000,0xe594006c,0xe3500000,0x03a05000,0xc3a05001,
  0xb3a05002,0xe5940070,0xe3500000,0x03a06000,0xc3a06001,0xb3a06002,0xe0850085,
  0xe0800006,0xe3500000,0x03a01000,0x13a01001,0xe28f2020,0xe7d23000,0xe24dd008,
  0xe58d3000,0xe3a00002,0xe1a0200d,0xeb009b81,0xe28dd008,0xe3a00000,0xe8bd8070,
  0x02040000,0x07060301,0x00000005]  # 3 derniers mots = table directions
ST_ADDR = 0x24356c  # onvif_PTZ_Stop (reecriture complete)
ST_WORDS = [0xe92d4010,0xe24dd008,0xe3a03000,0xe58d3000,0xe3a00002,0xe3a01000,
  0xe1a0200d,0xeb009abc,0xe28dd008,0xe3a00000,0xe8bd8010]
for addr, words, first, name in [(CM_ADDR,CM_WORDS,0xe92d40f0,"onvif_ContinuousMove"),
                                 (ST_ADDR,ST_WORDS,0xe92d4070,"onvif_PTZ_Stop")]:
    cur = struct.unpack_from('<I', data, addr-V2O)[0]
    assert cur==first, f"{name} @0x{addr:x}: {cur:08x} != {first:08x}"
    for i,w in enumerate(words):
        struct.pack_into('<I', data, addr-V2O+4*i, w)
    print(f"  OK ptz: {name:22} reecrit @0x{addr:x} ({len(words)} mots)")

# --- watchdog string ---
wo = 3528488
assert bytes(data[wo:wo+14])==b"/dev/watchdog\x00"
data[wo:wo+14]=b"/dev/null\x00\x00\x00\x00\x00"
print(f"  OK watchdog->/dev/null @0x{wo:x}")

open(OUT,"wb").write(data)
print("out md5:", hashlib.md5(data).hexdigest(), "->", OUT)
