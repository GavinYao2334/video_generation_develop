"""Backend messages in Chinese and English.

The page sends its language in the X-Lang header (or ?lang= on plain links). Errors are raised as
AppError(key, ...) and translated where they reach the user: the HTTP error handler, or the job wrapper
for background jobs (each job remembers the language of the request that started it).
"""
from __future__ import annotations

from fastapi import Request

LANGS = ("zh", "en")
DEFAULT = "zh"

MESSAGES = {
    # HTTP errors
    "project.notFound": {"zh": "项目不存在", "en": "Project not found"},
    "upload.unreadable": {"zh": "无法读取这个视频：{detail}", "en": "Can't read this video: {detail}"},
    "media.noVideo": {"zh": "文件里没有视频画面", "en": "The file has no video stream"},
    "resplit.noWords": {"zh": "还没有识别结果", "en": "There's no recognition result yet"},
    "export.busy": {"zh": "这个视频正在导出", "en": "This video is already being exported"},
    "export.none": {"zh": "还没有导出", "en": "Nothing has been exported yet"},
    # Background jobs
    "job.preparing": {"zh": "准备中…", "en": "Preparing…"},
    "job.failed": {"zh": "出错了", "en": "Something went wrong"},
    "proxy.making": {"zh": "生成预览副本(视频格式浏览器播不了)…",
                     "en": "Making a preview copy (the browser can't play this format)…"},
    "asr.loadingModel": {"zh": "加载识别模型(首次约 20 秒)…", "en": "Loading the speech model (about 20 s the first time)…"},
    "asr.extracting": {"zh": "提取音频…", "en": "Extracting audio…"},
    "asr.recognizing": {"zh": "识别语音…", "en": "Recognizing speech…"},
    "asr.splitting": {"zh": "断句…", "en": "Breaking lines…"},
    "asr.done": {"zh": "完成，共 {n} 条字幕", "en": "Done: {n} subtitles"},
    "asr.done.one": {"en": "Done: 1 subtitle"},
    "export.allCut": {"zh": "整段视频都被剪掉了", "en": "The whole video has been cut"},
    "export.nothing": {"zh": "没有剪辑也不烧录字幕，原视频就是结果，不需要导出",
                       "en": "No cuts and no burned-in subtitles: the original video is already the result, nothing to export"},
    "export.noCues": {"zh": "没有字幕可烧录", "en": "There are no subtitles to burn in"},
    "export.cutting": {"zh": "剪辑{burn}中({engine})，{n} 个片段…", "en": "Cutting{burn} ({engine}), {n} segments…"},
    "export.cutting.one": {"en": "Cutting{burn} ({engine}), 1 segment…"},
    "export.cuttingBurn": {"zh": "并烧录字幕", "en": " and burning in subtitles"},
    "export.burning": {"zh": "烧录中({engine})…", "en": "Burning in subtitles ({engine})…"},
    "export.mixing": {"zh": "混入录音中({engine})…", "en": "Mixing in the recordings ({engine})…"},
    "export.engineHw": {"zh": "硬件加速", "en": "hardware accelerated"},
    "export.engineCpu": {"zh": "CPU 高画质", "en": "CPU, high quality"},
    "export.done": {"zh": "导出完成，用时 {s} 秒", "en": "Export finished in {s} s"},
    "ffmpeg.failed": {"zh": "FFmpeg 出错：{detail}", "en": "FFmpeg error: {detail}"},
    # Footage library
    "library.notFound": {"zh": "素材批次不存在", "en": "Footage batch not found"},
    "library.busy": {"zh": "这个批次正在分析，等分析完再操作", "en": "This batch is being analyzed; try again when it's done"},
    "library.unreadable": {"zh": "无法读取 {name}：{detail}", "en": "Can't read {name}: {detail}"},
    "library.badPhoto": {"zh": "不是能识别的图片", "en": "Not a recognizable image"},
    "library.noSource": {"zh": "素材文件不存在", "en": "Source file not found"},
    "library.noShot": {"zh": "镜头不存在", "en": "Shot not found"},
    "library.badStatus": {"zh": "镜头状态只能是保留或排除", "en": "A shot can only be kept or excluded"},
    "library.noFrame": {"zh": "无法在 {t} 秒处抽帧", "en": "Couldn't grab a frame at {t} s"},
    "library.missingDeps": {"zh": "缺少 Python 包 {name}。请在程序文件夹里运行 .venv\\Scripts\\python.exe -m pip install -r requirements.txt，再重新启动",
                            "en": "The Python package {name} is missing. In the program folder run "
                                  ".venv\\Scripts\\python.exe -m pip install -r requirements.txt, then restart"},
    "library.defaultName": {"zh": "素材 {date}", "en": "Footage {date}"},
    "lib.scanning": {"zh": "分析 {name}（{i}/{n}）：切镜头…", "en": "Analyzing {name} ({i}/{n}): finding shots…"},
    "lib.keyframes": {"zh": "分析 {name}（{i}/{n}）：抽关键帧…", "en": "Analyzing {name} ({i}/{n}): grabbing keyframes…"},
    "lib.photo": {"zh": "处理照片 {name}（{i}/{n}）…", "en": "Processing photo {name} ({i}/{n})…"},
    "lib.asr": {"zh": "识别口播 {name}（{i}/{n}）…", "en": "Recognizing speech in {name} ({i}/{n})…"},
    "lib.done": {"zh": "完成，共 {n} 个镜头", "en": "Done: {n} shots"},
    "lib.done.one": {"en": "Done: 1 shot"},
    # Shot understanding
    "und.waitAnalysis": {"zh": "素材还在分析，等分析完再做镜头理解", "en": "The footage is still being analyzed; run shot understanding when it's done"},
    "und.progress": {"zh": "镜头理解 {i}/{n} · 已用 {tokens} tokens", "en": "Understanding shots {i}/{n} · {tokens} tokens used"},
    "und.progressCost": {"zh": "镜头理解 {i}/{n} · 已用 {tokens} tokens（约 ¥{cost}）",
                         "en": "Understanding shots {i}/{n} · {tokens} tokens used (about ¥{cost})"},
    "und.done": {"zh": "完成：理解了 {n} 个镜头，用了 {tokens} tokens", "en": "Done: {n} shots understood, {tokens} tokens used"},
    "und.done.one": {"en": "Done: 1 shot understood, {tokens} tokens used"},
    "und.doneFailed": {"zh": "完成：{n} 个成功，{failed} 个失败（鼠标停在镜头上可以看原因），用了 {tokens} tokens",
                       "en": "Done: {n} succeeded, {failed} failed (hover over a shot to see why), {tokens} tokens used"},
    "und.stopped": {"zh": "已停止：处理了 {i}/{n} 个镜头，用了 {tokens} tokens",
                    "en": "Stopped: {i}/{n} shots processed, {tokens} tokens used"},
    "und.badTags": {"zh": "标签格式不对：{detail}", "en": "The tags aren't in the expected format: {detail}"},
    # Reference videos and style templates
    "ref.videoOnly": {"zh": "参考视频只能是视频文件", "en": "A reference has to be a video file"},
    "ref.oneVideo": {"zh": "一条参考视频单独放一个参考；其他视频请拖到首页的“参考视频”区域",
                     "en": "Each reference holds one video; drop other videos onto “Reference videos” on the home page"},
    "ref.discarded": {"zh": "原视频已删除，只保留了分析结果", "en": "The video file was deleted; only its analysis is kept"},
    "ref.notAnalyzed": {"zh": "视频还没分析完，等分析完再删除", "en": "The video isn't fully analyzed yet; delete it when it's done"},
    "ref.notReference": {"zh": "这不是参考视频", "en": "This isn't a reference video"},
    "ref.noVideo": {"zh": "还没有上传参考视频", "en": "No reference video has been uploaded yet"},
    "ref.waitAnalysis": {"zh": "参考视频还在分析，等分析完再生成模板",
                         "en": "The reference video is still being analyzed; make the template when it's done"},
    "ref.noShots": {"zh": "参考视频里没有找到镜头", "en": "No shots were found in the reference video"},
    "tpl.notFound": {"zh": "模板不存在", "en": "Template not found"},
    "tpl.badEdit": {"zh": "模板内容不对：{detail}", "en": "The template isn't valid: {detail}"},
    "tpl.allFailed": {"zh": "所有镜头的画面分析都失败了，没法生成模板（鼠标停在镜头上可以看原因）",
                      "en": "Every shot failed to be analyzed, so no template could be made (hover over a shot to see why)"},
    "tpl.summarizing": {"zh": "用 {model} 总结风格模板…", "en": "Summarizing the style template with {model}…"},
    "tpl.done": {"zh": "风格模板已生成：{name}，用了 {tokens} tokens", "en": "Style template ready: {name}, {tokens} tokens used"},
    "tpl.doneFailed": {"zh": "风格模板已生成：{name}（{failed} 个镜头画面分析失败，按其余镜头总结），用了 {tokens} tokens",
                       "en": "Style template ready: {name} ({failed} shots couldn't be analyzed; summarized from the rest), "
                             "{tokens} tokens used"},
    "tpl.stopped": {"zh": "已停止，没有生成模板（用了 {tokens} tokens）", "en": "Stopped; no template was made ({tokens} tokens used)"},
    # Edit plans
    "plan.notFootage": {"zh": "只有素材批次能编排成片", "en": "Only footage batches can be made into a video"},
    "plan.wait": {"zh": "这个批次还在分析或理解镜头，等完成后再编排",
                  "en": "This batch is still being analyzed or its shots understood; plan the video when that's done"},
    "plan.noTags": {"zh": "还没有理解过的镜头。先点“镜头理解”，编排时模型要读镜头的标签",
                    "en": "No shot has been understood yet. Click “Understand shots” first: planning reads the shots' tags"},
    "plan.badBrief": {"zh": "编排要求不对：{detail}", "en": "The request isn't valid: {detail}"},
    "plan.progress": {"zh": "编排中：完成 {i}/{n} 个版本 · 已用 {tokens} tokens",
                      "en": "Planning: {i}/{n} versions done · {tokens} tokens used"},
    "plan.done": {"zh": "完成：生成了 {n} 个版本，用了 {tokens} tokens", "en": "Done: {n} versions, {tokens} tokens used"},
    "plan.done.one": {"en": "Done: 1 version, {tokens} tokens used"},
    "plan.doneSome": {"zh": "生成了 {n} 个版本，{failed} 个失败（{error}），用了 {tokens} tokens",
                      "en": "{n} versions made, {failed} failed ({error}), {tokens} tokens used"},
    "plan.stopped": {"zh": "已停止，没有保存编排（用了 {tokens} tokens）", "en": "Stopped; no plan was saved ({tokens} tokens used)"},
    "plan.notFound": {"zh": "编排方案不存在", "en": "Edit plan not found"},
    "plan.noVersion": {"zh": "这个版本不存在", "en": "That version doesn't exist"},
    "plan.noSegment": {"zh": "这一段不存在", "en": "That segment doesn't exist"},
    "plan.noFreeShots": {"zh": "没有其他可用的镜头了", "en": "There are no other usable shots"},
    "plan.badEdit": {"zh": "剪辑清单格式不对：{detail}", "en": "The edit list isn't valid: {detail}"},
    "plan.chk.noShot": {"zh": "第 {i} 段：镜头 {shot} 不存在", "en": "Segment {i}: shot {shot} doesn't exist"},
    "plan.chk.excluded": {"zh": "第 {i} 段：镜头 {shot} 已被排除", "en": "Segment {i}: shot {shot} is excluded"},
    "plan.chk.dup": {"zh": "第 {i} 段：镜头 {shot} 和第 {j} 段重复", "en": "Segment {i}: shot {shot} is already used in segment {j}"},
    "plan.chk.short": {"zh": "第 {i} 段只有 {d} 秒，太短", "en": "Segment {i} is only {d} s long"},
    "plan.chk.words": {"zh": "第 {i} 段的文字里有广告法风险词“{word}”", "en": "Segment {i} uses “{word}”, which advertising law forbids"},
    "plan.chk.titleWords": {"zh": "标题里有广告法风险词“{word}”", "en": "The title uses “{word}”, which advertising law forbids"},
    "plan.chk.capLong": {"zh": "第 {i} 段字幕 {n} 个字，{d} 秒读不完", "en": "Segment {i}: {n} caption characters can't be read in {d} s"},
    "plan.chk.total": {"zh": "总时长 {total} 秒，目标 {target} 秒", "en": "Total {total} s, target {target} s"},
    "plan.chk.must": {"zh": "必用镜头 {shot} 没有用上", "en": "Must-use shot {shot} isn't used"},
    "render.badOptions": {"zh": "生成成片的选项不对：{detail}", "en": "Invalid render option: {detail}"},
    "render.noMusic": {"zh": "背景音乐“{name}”不存在", "en": "Background music “{name}” doesn't exist"},
    "render.badShot": {"zh": "第 {i} 段的镜头 {shot} 不存在，先换一个镜头", "en": "Segment {i}: shot {shot} doesn't exist; change the shot first"},
    "render.noFile": {"zh": "第 {i} 段（镜头 {shot}）的素材文件找不到了", "en": "Segment {i} (shot {shot}): the footage file is missing"},
    "render.wait": {"zh": "这个批次还有任务在运行，等完成后再生成成片", "en": "This batch has a job running; render when it's done"},
    "render.clips": {"zh": "处理镜头 {i} / {n}…", "en": "Processing segments {i} / {n}…"},
    "render.joining": {"zh": "拼接…", "en": "Joining…"},
    "render.mixing": {"zh": "混音、统一音量、加花字…", "en": "Mixing sound, levelling loudness, adding on-screen text…"},
    "render.asr": {"zh": "识别口播字幕…", "en": "Recognizing speech for subtitles…"},
    "render.done": {"zh": "成片已生成：{dur} 秒，{n} 条字幕", "en": "Video ready: {dur} s, {n} subtitles"},
    "render.done.one": {"en": "Video ready: {dur} s, 1 subtitle"},
    "render.angle.steady": {"zh": "稳妥版", "en": "safe"},
    "render.angle.selling": {"zh": "卖点版", "en": "selling-points"},
    "render.angle.mood": {"zh": "氛围版", "en": "mood"},
    "music.badType": {"zh": "只支持音频文件（mp3、m4a、wav、flac 等）", "en": "Only audio files are supported (mp3, m4a, wav, flac...)"},
    "music.unreadable": {"zh": "这个文件里没有能用的音频", "en": "This file has no usable audio"},
    "music.notFound": {"zh": "背景音乐不存在", "en": "Music file not found"},
    # Edit suggestions
    "review.noWords": {"zh": "还没有识别结果，先在“字幕”页生成字幕", "en": "There's no recognition result yet; generate subtitles first"},
    "review.noLines": {"zh": "还没有字幕", "en": "There are no subtitles yet"},
    "review.badOptions": {"zh": "检查选项不对：{detail}", "en": "Invalid review option: {detail}"},
    "review.asking": {"zh": "{model} 正在看字幕（{n} 行）…", "en": "{model} is reading the subtitles ({n} lines)…"},
    "review.done": {"zh": "找到 {n} 条建议（{tokens} token）", "en": "{n} suggestions ({tokens} tokens)"},
    "review.done.one": {"en": "1 suggestion ({tokens} tokens)"},
    "review.doneCost": {"zh": "找到 {n} 条建议（{tokens} token，约 ¥{cost}）", "en": "{n} suggestions ({tokens} tokens, about ¥{cost})"},
    "review.doneCost.one": {"en": "1 suggestion ({tokens} tokens, about ¥{cost})"},
    "review.noRequest": {"zh": "先写一句要求", "en": "Write a request first"},
    "review.busy": {"zh": "上一次检查还没完成，请稍等", "en": "The previous check is still running; please wait"},
    "review.refining": {"zh": "{model} 正在按要求调整…", "en": "{model} is working on your request…"},
    "review.refined": {"zh": "AI：{reply}（{n} 条建议）", "en": "AI: {reply} ({n} suggestions)"},
    "review.refined.one": {"en": "AI: {reply} (1 suggestion)"},
    # Proofreading and English subtitles
    "subai.busy": {"zh": "上一个纠错或翻译还没完成，请稍等", "en": "The previous proofread or translation is still running; please wait"},
    "fix.badLang": {"zh": "纠错的语言只能是中文、英文或两种都查", "en": "Proofreading language must be Chinese, English or both"},
    "fix.noEn": {"zh": "还没有英文字幕，先点“翻译成英文”", "en": "There are no English subtitles yet; translate first"},
    "fix.allCut": {"zh": "字幕全都剪掉了，没有要检查的行（剪掉的行不查）",
                   "en": "Every subtitle line is cut; there is nothing to proofread (cut lines are skipped)"},
    "fix.asking": {"zh": "{model} 正在校对字幕（{n} 行）…", "en": "{model} is proofreading the subtitles ({n} lines)…"},
    "fix.done": {"zh": "找到 {n} 处可能的错字（{tokens} token）", "en": "{n} possible mistakes ({tokens} tokens)"},
    "fix.done.one": {"en": "1 possible mistake ({tokens} tokens)"},
    "fix.doneCost": {"zh": "找到 {n} 处可能的错字（{tokens} token，约 ¥{cost}）", "en": "{n} possible mistakes ({tokens} tokens, about ¥{cost})"},
    "fix.doneCost.one": {"en": "1 possible mistake ({tokens} tokens, about ¥{cost})"},
    "trans.badMode": {"zh": "翻译方式只能是“补翻”或“全部重翻”", "en": "Translation mode must be missing or all"},
    "trans.nothing": {"zh": "没有要翻译的行（剪掉的行不翻）", "en": "No lines to translate (cut lines are skipped)"},
    "trans.asking": {"zh": "{model} 正在翻译 {n} 行（第 {k}/{total} 批）…", "en": "{model} is translating {n} lines (batch {k}/{total})…"},
    "trans.done": {"zh": "翻译了 {n} 行（{tokens} token）", "en": "Translated {n} lines ({tokens} tokens)"},
    "trans.done.one": {"en": "Translated 1 line ({tokens} tokens)"},
    "trans.doneCost": {"zh": "翻译了 {n} 行（{tokens} token，约 ¥{cost}）", "en": "Translated {n} lines ({tokens} tokens, about ¥{cost})"},
    "trans.doneCost.one": {"en": "Translated 1 line ({tokens} tokens, about ¥{cost})"},
    "trans.missing": {"zh": "有 {n} 行没翻出来（或翻译时被改过），再点一次“翻译成英文”会补上", "en": "{n} lines weren't translated (or were edited meanwhile); translate again to fill them in"},
    "trans.missing.one": {"en": "1 line wasn't translated (or was edited meanwhile); translate again to fill it in"},
    # Vlog rough cut
    "vlog.notFound": {"zh": "Vlog 草稿不存在", "en": "Vlog draft not found"},
    "vlog.defaultName": {"zh": "Vlog {date}", "en": "Vlog {date}"},
    "vlog.videoOnly": {"zh": "Vlog 粗剪只用视频，“{name}”不是视频", "en": "Vlog rough cuts take videos only; “{name}” isn't a video"},
    "vlog.unreadable": {"zh": "无法读取“{name}”：{detail}", "en": "Can't read “{name}”: {detail}"},
    "vlog.tooShort": {"zh": "视频太短", "en": "the video is too short"},
    "vlog.noClip": {"zh": "片段不存在", "en": "Clip not found"},
    "vlog.busy": {"zh": "这个草稿正在拼接，等完成后再改", "en": "This draft is being joined; change it when that's done"},
    "vlog.empty": {"zh": "至少勾选一个片段", "en": "Tick at least one clip"},
    "vlog.clips": {"zh": "统一画面和声音：片段 {i} / {n}…", "en": "Matching picture and sound: clip {i} / {n}…"},
    "vlog.joining": {"zh": "拼接…", "en": "Joining…"},
    "vlog.asr": {"zh": "识别字幕…", "en": "Recognizing speech for subtitles…"},
    "vlog.done": {"zh": "粗剪完成：{dur} 秒，{n} 条字幕", "en": "Rough cut ready: {dur} s, {n} subtitles"},
    "vlog.done.one": {"en": "Rough cut ready: {dur} s, 1 subtitle"},
    "vlog.asrFailed": {"zh": "视频已拼好，但识别字幕失败：{detail}。可以在“字幕”页点“生成字幕”再试",
                       "en": "The video is joined, but speech recognition failed: {detail}. Click “Generate subtitles” on the Subtitles tab to try again"},
    # Model calls
    "llm.stopped": {"zh": "已停止", "en": "Stopped"},
    "llm.badKey": {"zh": "{provider} 的 API key 无效，请检查 config.toml", "en": "The {provider} API key was rejected; check config.toml"},
    "llm.denied": {"zh": "{provider} 拒绝了请求（模型没开通，或者余额不足？）：{detail}",
                   "en": "{provider} refused the request (model not enabled, or out of credit?): {detail}"},
    "llm.noModel": {"zh": "找不到模型 {model}，请检查 config.toml：{detail}", "en": "Model {model} not found; check config.toml: {detail}"},
    "llm.badRequest": {"zh": "请求被拒绝：{detail}", "en": "The request was rejected: {detail}"},
    "llm.offline": {"zh": "连不上 {provider}，请检查网络", "en": "Can't reach {provider}; check the network"},
    "llm.rateLimit": {"zh": "{provider} 一直提示请求太多或额度用完：{detail}。可以把 config.toml 里的 concurrency 调小",
                      "en": "{provider} keeps reporting too many requests or no quota left: {detail}. Try a lower concurrency in config.toml"},
    "llm.server": {"zh": "模型服务出错：{detail}", "en": "The model service returned an error: {detail}"},
    "llm.badJson": {"zh": "模型返回的格式不对：{detail}", "en": "The model's reply wasn't in the expected format: {detail}"},
    # Re-recorded lines and voice-over (audio.py)
    "take.unreadable": {"zh": "读不了这段录音：{detail}", "en": "Can't read this recording: {detail}"},
    "take.noSpeech": {"zh": "录音里没听到说话声，检查一下麦克风是不是选对了、有没有静音",
                      "en": "No speech in the recording. Check that the right microphone is chosen and not muted"},
    "take.empty": {"zh": "录音是空的", "en": "The recording is empty"},
    "take.tooBig": {"zh": "录音太长了", "en": "The recording is too long"},
    "take.bad": {"zh": "找不到这段录音", "en": "Recording not found"},
    # Cover maker (api_cover.py)
    "cover.badImage": {"zh": "这个文件不是能用的图片（支持 PNG、JPG、WebP、GIF）",
                       "en": "This file isn't a picture that can be used (PNG, JPG, WebP or GIF)"},
    "cover.tooBig": {"zh": "文件太大了", "en": "The file is too big"},
    "cover.bad": {"zh": "封面数据有误", "en": "The cover data is malformed"},
    "cover.noFile": {"zh": "找不到这个文件", "en": "File not found"},
    "coverStyle.badName": {"zh": "模板名要 1～40 个字，不能有 / 和 \\",
                            "en": "A template name needs 1 to 40 characters, without / or \\"},
    "coverStyle.tooMany": {"zh": "模板最多 {n} 个，先删掉一些", "en": "At most {n} templates; delete some first"},
    # Title and description (publish.py)
    "publish.busy": {"zh": "上一次还在生成，请稍等", "en": "The previous one is still being written; please wait"},
    "publish.badPlatform": {"zh": "只支持 B 站和 YouTube", "en": "Only Bilibili and YouTube are supported"},
    # Output file name suffixes
    "file.cut": {"zh": "_粗剪", "en": "_cut"},
    "file.burn": {"zh": "_字幕", "en": "_subtitled"},
    # config.toml
    "config.bad": {"zh": "config.toml 格式有误：{detail}", "en": "config.toml is malformed: {detail}"},
    "config.noModel": {"zh": "config.toml 里没有配置 [models.{role}]", "en": "config.toml has no [models.{role}] section"},
    "config.noProvider": {"zh": "config.toml 里没有配置 [providers.{provider}]",
                          "en": "config.toml has no [providers.{provider}] section"},
    "config.noKey": {"zh": "还没有填 {provider} 的 API key（config.toml）",
                     "en": "No API key set for {provider} yet (config.toml)"},
}


def t(key: str, lang: str = DEFAULT, **kw) -> str:
    """Message in the given language. Plurals: when n == 1 and "<key>.one" has this language, that is used."""
    one = MESSAGES.get(key + ".one", {}).get(lang) if kw.get("n") == 1 else None
    m = MESSAGES[key]
    return (one or m.get(lang) or m[DEFAULT]).format(**kw)


def req_lang(request: Request) -> str:
    """Language of a request: ?lang= first (download links), then the X-Lang header, else Chinese."""
    lang = request.query_params.get("lang") or request.headers.get("x-lang") or DEFAULT
    return lang if lang in LANGS else DEFAULT


class AppError(Exception):
    """An error meant for the user. Carries a message key, not text, so it can be shown in either language."""

    def __init__(self, key: str, status: int = 400, **kw):
        super().__init__(t(key, DEFAULT, **kw))
        self.key, self.status, self.kw = key, status, kw

    def text(self, lang: str = DEFAULT) -> str:
        # Translate AppError arguments too (e.g. upload.unreadable wrapping media.noVideo)
        kw = {k: (v.text(lang) if isinstance(v, AppError) else v) for k, v in self.kw.items()}
        return t(self.key, lang, **kw)
