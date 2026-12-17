"""Operational MVP calls require an externally pinned release/runtime binding."""
from pathlib import Path
import sys

# Developer checkout convenience only. Published Skill uses its verified scripts/release.py.
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'tools'))
from release_cli import main

if __name__=='__main__':raise SystemExit(main(['run',*sys.argv[1:]]))
