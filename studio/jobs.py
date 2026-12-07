"""后台任务：耗时操作(转码、识别、导出)放到线程里跑，前端轮询 /api/jobs/{id} 看进度。"""
from __future__ import annotations

import threading
import time
import uuid

JOBS: dict[str, dict] = {}


def new_job(kind: str, pid: str) -> dict:
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "kind": kind, "project": pid, "status": "running",
           "progress": 0.0, "message": "准备中…", "error": None, "started": time.time()}
    JOBS[jid] = job
    return job


def run_job(job: dict, fn, *args) -> None:
    def wrapper():
        try:
            fn(job, *args)
            job["status"], job["progress"] = "done", 1.0
        except Exception as e:  # noqa: BLE001
            job["status"], job["error"] = "error", str(e)
            job["message"] = "出错了"
    threading.Thread(target=wrapper, daemon=True).start()
