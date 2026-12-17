#!/usr/bin/env python3
"""Send key presses to the guest through the QEMU monitor: keys.py [pause_ms:] key [key ...]"""
import os
import socket
import sys
import time
from pathlib import Path

sock = socket.socket(socket.AF_UNIX)
sock.connect(os.environ.get("NCS_QEMU_MONITOR", str(Path.home() / ".cache" / "ncs_minacraft_rce" / "qemu" / "monitor.sock")))
time.sleep(0.3)
try:
    sock.recv(65536)
except OSError:
    pass
for key in sys.argv[1:]:
    if key.endswith(":") and key[:-1].isdigit():
        time.sleep(int(key[:-1]) / 1000)
        continue
    sock.sendall(f"sendkey {key}\n".encode())
    time.sleep(0.3)
time.sleep(0.5)
try:
    sock.recv(65536)
except OSError:
    pass
sock.close()
