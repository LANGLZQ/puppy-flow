#!/usr/bin/env python3
import subprocess, sys
cmd=[sys.executable,"-m","PyInstaller","--noconfirm","--onefile","--windowed","--name","puppy-flow","--collect-all","flowcore","puppy_flow.py"]
print("Running:"," ".join(cmd)); raise SystemExit(subprocess.call(cmd))
