"""Argument-free entry point for the Windows user logon task."""
from pathlib import Path
import traceback

if __name__=='__main__':
    try:
        from lifecycle import supervise
        supervise(Path(__file__).with_name('config.json'))
    except Exception:
        Path(__file__).with_name('startup-error.log').write_text(traceback.format_exc(),encoding='utf-8')
