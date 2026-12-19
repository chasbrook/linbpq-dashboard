#!/usr/bin/env python3
"""Builds docker-compose.single.yml: the same compose with app.py packed inside it, so it can be
pasted into a NAS Docker UI (UGREEN, Synology, Portainer, ...) with no git clone or extra files.

The app goes in compressed (zlib + base64) because Linux refuses a single command argument over
128 KB, and the plain app is bigger than that.   Usage: python3 tools/make_single_compose.py"""
import base64, os, sys, textwrap, zlib

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
comp = open(os.path.join(root, "docker-compose.yml")).read()
app = open(os.path.join(root, "app.py")).read()
if "$" in app:
    sys.exit("app.py must not contain '$' (compose would treat it as a variable)")
compile(app, "app.py", "exec")
b64 = base64.b64encode(zlib.compress(app.encode("utf-8"), 9)).decode()
loader = ("# app.py, compressed so it fits in one command argument. The readable source is app.py\n"
          "# in the repository; rebuild this file with tools/make_single_compose.py.\n"
          "import base64, zlib\n"
          "exec(compile(zlib.decompress(base64.b64decode('''\n" + "\n".join(textwrap.wrap(b64, 100)) +
          "\n''')).decode('utf-8'), 'app.py', 'exec'))")
if len(loader.encode()) > 100000:
    sys.exit("packed app is %d bytes; Linux's limit for one argument is 131072" % len(loader))
mount = "      - ./app.py:/app/app.py:ro\n"
cmd = '    command: ["python", "-u", "/app/app.py"]\n'
if mount not in comp or cmd not in comp:
    sys.exit("docker-compose.yml doesn't have the expected app.py mount and command lines")
body = "\n".join(("        " + l) if l.strip() else "" for l in loader.split("\n"))
out = comp.replace(mount, "").replace(cmd, '    entrypoint: ["python", "-u", "-c"]\n    command:\n      - |\n' + body + "\n")
out = "# SINGLE-FILE VERSION: paste this whole file into your Docker UI.\n" + out
open(os.path.join(root, "docker-compose.single.yml"), "w").write(out)
print("docker-compose.single.yml written, %d bytes" % len(out))
