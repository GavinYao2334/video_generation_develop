r"""
字幕工作台：本地网页 app

启动:  .venv\Scripts\python.exe app.py      然后浏览器打开 http://127.0.0.1:8765
只监听本机地址，视频不会离开这台电脑。

这个文件只负责组装：具体功能在 studio/ 下面
  studio/api_subtitle.py  字幕剪辑的网页接口
  studio/projects.py      项目存储      studio/asr.py      语音识别
  studio/cutting.py       剪辑和导出    studio/media.py    FFmpeg 封装
  studio/jobs.py          后台任务      studio/config.py   路径和模型配置(config.toml)
"""
from __future__ import annotations

import sys
import threading
import webbrowser

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

import subtitle as core
from studio import config
from studio.api_subtitle import router as subtitle_router
from studio.asr import ensure_model
from studio.jobs import JOBS

core.ensure_user_files()
config.ensure_config()

app = FastAPI(title="字幕工作台")
app.include_router(subtitle_router)


@app.get("/api/jobs/{jid}")
def api_job(jid: str):
    if jid not in JOBS:
        raise HTTPException(404)
    return JOBS[jid]


@app.get("/api/llm")
def api_llm():
    """大模型配置概况(用哪家、哪个模型、key 填没填)，不含 key 本身。"""
    return config.llm_status()


@app.exception_handler(HTTPException)
async def http_err(_, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


app.mount("/", StaticFiles(directory=config.ROOT / "web", html=True), name="web")


def main() -> None:
    import uvicorn
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    # 后台预加载模型，第一次点“生成字幕”就不用等
    threading.Thread(target=lambda: _safe(ensure_model), daemon=True).start()
    url = f"http://{config.HOST}:{config.PORT}"
    print(f"字幕工作台已启动：{url}  (关闭这个窗口即退出)", flush=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")


def _safe(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        print("模型加载失败：", e, flush=True)


if __name__ == "__main__":
    main()
