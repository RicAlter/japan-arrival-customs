"""Standalone entry for the shipped local library commands."""
from pathlib import Path
import json
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebuild_mvp.local_library import main

if __name__ == '__main__':
    try:
        main()
    except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
        code,sep,message=str(exc).partition(': ')
        if getattr(exc, 'code', None):
            code,sep,message=exc.code,': ',str(exc)
        if not sep or code not in {'CONFIG_INVALID','INPUT_INVALID','SOURCE_CHANGED','TASK_CONFLICT'}:
            code,message='CONFIG_INVALID',str(exc)
        print(json.dumps({'status':'failed','business_files':[],
                          'error':{'code':code,'message':message}},ensure_ascii=False))
        raise SystemExit(1)
