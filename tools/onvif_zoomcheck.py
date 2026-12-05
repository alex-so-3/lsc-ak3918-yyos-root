#!/usr/bin/env python3
# Interroge la camera ONVIF : GetNodes + GetConfigurations + GetConfigurationOptions
# pour voir ou apparaissent les espaces ZOOM (ce que Frigate / un client ONVIF lit).
# Config via variables d'environnement :
#   CAM_HOST=192.168.1.x  ONVIF_USER=admin  ONVIF_PASS=xxxx  [ONVIF_PORT=5000]  ./onvif_zoomcheck.py
import socket, hashlib, base64, os, datetime, re, urllib.request

HOST=os.environ.get("CAM_HOST","192.168.1.50")
PORT=int(os.environ.get("ONVIF_PORT","5000"))
USER=os.environ.get("ONVIF_USER","admin")
PW=os.environ.get("ONVIF_PASS","")
URL=f"http://{HOST}:{PORT}/onvif/device_service"
PTZURL=f"http://{HOST}:{PORT}/onvif/ptz_service"

def wsse():
    nonce=os.urandom(16)
    created=datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    digest=base64.b64encode(hashlib.sha1(nonce+created.encode()+PW.encode()).digest()).decode()
    n64=base64.b64encode(nonce).decode()
    return f'''<Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">
<UsernameToken><Username>{USER}</Username>
<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</Password>
<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{n64}</Nonce>
<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created>
</UsernameToken></Security>'''

def call(url, body, action):
    env=f'''<?xml version="1.0" encoding="UTF-8"?>
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
 xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl"
 xmlns:tt="http://www.onvif.org/ver10/schema">
<s:Header>{wsse()}</s:Header>
<s:Body>{body}</s:Body></s:Envelope>'''
    req=urllib.request.Request(url, env.encode(),
        {"Content-Type":f'application/soap+xml; charset=utf-8; action="{action}"'})
    try:
        return urllib.request.urlopen(req, timeout=8).read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return "HTTPError "+str(e.code)+": "+e.read().decode(errors="replace")[:800]
    except Exception as e:
        return "ERR: "+repr(e)

def zoom_lines(xml):
    return [l.strip() for l in re.split(r'><', xml) if 'oom' in l]

print("===== GetNodes =====")
r=call(PTZURL, "<tptz:GetNodes/>", "http://www.onvif.org/ver20/ptz/wsdl/GetNodes")
print("len",len(r))
for z in set(re.findall(r'[A-Za-z]*Zoom[A-Za-z]*', r)): print("  zoom-tag:",z)
print("  ContinuousZoomVelocitySpace present:", "ContinuousZoomVelocitySpace" in r)

print("\n===== GetConfigurations =====")
rc=call(PTZURL, "<tptz:GetConfigurations/>", "http://www.onvif.org/ver20/ptz/wsdl/GetConfigurations")
tok=re.search(r'token="([^"]+)"', rc)
print("  token:", tok.group(1) if tok else "(aucun)", "| len", len(rc))

print("\n===== GetConfigurationOptions =====")
if tok:
    body=f'<tptz:GetConfigurationOptions><tptz:ConfigurationToken>{tok.group(1)}</tptz:ConfigurationToken></tptz:GetConfigurationOptions>'
    ro=call(PTZURL, body, "http://www.onvif.org/ver20/ptz/wsdl/GetConfigurationOptions")
    print("  len",len(ro))
    for z in set(re.findall(r'[A-Za-z]*Zoom[A-Za-z]*', ro)): print("  zoom-tag:",z)
    print("  ContinuousZoomVelocitySpace present:", "ContinuousZoomVelocitySpace" in ro)
    print("  --- extrait ---")
    print(ro[:600])
else:
    print("  pas de token -> skip")
