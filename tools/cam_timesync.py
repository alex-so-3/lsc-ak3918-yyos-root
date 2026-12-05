#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cam_timesync.py - Synchronise l'horloge de la camera LSC AK3918.

Pourquoi : la camera n'a AUCUN client reseau dans son busybox (pas de
ntpd/wget/nc), pas de hwclock, et son RTC (/dev/rtc0) n'a pas de pile -> elle
repart a 1970 a chaque boot. La seule solution est de POUSSER l'heure depuis une
machine allumee du LAN (ici le serveur Frigate), via le telnetd busybox
(-l /bin/sh) deja ouvert par hack.sh sur la camera.

On pousse l'heure LOCALE du serveur (et non UTC) : la camera a TZ vide, donc elle
affiche telles quelles les valeurs recues -> l'horodatage OSD colle a l'heure
murale et suit l'heure d'ete/hiver automatiquement (c'est le serveur qui gere).

Dependances : python3 standard uniquement. Aucune lib externe.
Config : variable d'environnement CAM_HOST (defaut 192.168.1.50), CAM_PORT (23).
Usage  : CAM_HOST=192.168.1.x python3 cam_timesync.py        (silencieux sauf erreur)
         CAM_HOST=192.168.1.x python3 cam_timesync.py -v      (affiche l'heure relue)
A lancer via cron (toutes les 10 min + @reboot).
"""
import os, socket, sys, time

CAM_HOST = os.environ.get("CAM_HOST", "192.168.1.50")
CAM_PORT = int(os.environ.get("CAM_PORT", "23"))
CONNECT_TIMEOUT = 8
VERBOSE = "-v" in sys.argv


def set_time():
    t = time.localtime()
    # format busybox 'date' : MMDDhhmmYYYY.ss  (sans aucun '%' -> safe en crontab)
    stamp = "".join(str(v).zfill(2) for v in
                    (t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min)) \
            + str(t.tm_year) + "." + str(t.tm_sec).zfill(2)
    try:
        s = socket.create_connection((CAM_HOST, CAM_PORT), timeout=CONNECT_TIMEOUT)
    except OSError as e:
        print(f"cam_timesync: camera injoignable ({CAM_HOST}:{CAM_PORT}): {e}",
              file=sys.stderr)
        return 1
    try:
        time.sleep(1.0)                       # laisser le shell telnet demarrer
        s.sendall(("date -u " + stamp + "\n").encode())  # -u : poser les valeurs telles quelles
        time.sleep(0.5)
        if VERBOSE:
            s.settimeout(1.5)
            s.sendall(b"date\n")
            time.sleep(0.6)
            buf = b""
            try:
                while True:
                    d = s.recv(4096)
                    if not d:
                        break
                    buf += d
            except socket.timeout:
                pass
            txt = bytes(b for b in buf if b < 128).decode(errors="replace")
            line = next((l.strip() for l in reversed(txt.splitlines())
                         if l.strip()[:3] in
                         ("Mon","Tue","Wed","Thu","Fri","Sat","Sun")), "")
            print(f"cam_timesync: envoye {stamp} -> camera affiche: {line or '(?)'}")
    finally:
        s.close()
    return 0


if __name__ == "__main__":
    sys.exit(set_time())
