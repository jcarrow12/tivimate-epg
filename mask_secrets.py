#!/usr/bin/env python3
"""Register credential variants with the GitHub Actions log masker.

Run this before the build. It prints only ::add-mask:: commands and never
echoes secrets through the shell.
"""
import build_epg

if __name__ == "__main__":
    build_epg.emit_masks()
