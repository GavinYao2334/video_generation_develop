# Cutout models / 抠图模型

The cover maker's **Cut out** runs two models on this computer (`studio/cutout.py`). They are large, so they are
not in git: download them into this folder with exactly these names. Without them the Cut out buttons say the
models are missing; everything else works.

封面制作里的“抠图”用两个本机模型（`studio/cutout.py`）。文件很大，不放进 git：按下面的名字下载到这个文件夹。
没有它们时抠图按钮会提示缺模型，其他功能不受影响。

| File (in `models/`) | Source | Bytes | SHA-256 |
|---|---|---|---|
| `birefnet-lite/model.onnx` | https://huggingface.co/onnx-community/BiRefNet_lite-ONNX/resolve/main/onnx/model.onnx | 224,005,088 | `5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333` |
| `birefnet-lite/config.json` | https://huggingface.co/onnx-community/BiRefNet_lite-ONNX/resolve/main/config.json | 81 | `50acd2d700ee3d5facdcf3aab2312bb586372726dce8bdd5741bdae0ca6eb84f` |
| `birefnet-lite/preprocessor_config.json` | https://huggingface.co/onnx-community/BiRefNet_lite-ONNX/resolve/main/preprocessor_config.json | 391 | `447d9ccb2c4129ab0ca045fc293e7d79dbc45e293ac1e94818d865db77f65a54` |
| `sam2.1-hiera-small/model.safetensors` | https://huggingface.co/facebook/sam2.1-hiera-small/resolve/main/model.safetensors | 184,305,280 | `0a4067b11ce1e23d5229203f11c718a823060d15a4b23fa2372a7d4b77cbbc60` |
| `sam2.1-hiera-small/config.json` | https://huggingface.co/facebook/sam2.1-hiera-small/resolve/main/config.json | 5,698 | `97ff9f65b76d107acda4247885f0a5555d0048850ae3c5f97183df289aaecde9` |
| `sam2.1-hiera-small/preprocessor_config.json` | https://huggingface.co/facebook/sam2.1-hiera-small/resolve/main/preprocessor_config.json | 683 | `6ebf229ee259368ce4a8d4f2fe893a72b053023710853e257253939e601f583d` |
| `sam2.1-hiera-small/processor_config.json` | https://huggingface.co/facebook/sam2.1-hiera-small/resolve/main/processor_config.json | 95 | `f8a68e865cfad115c1c2763f3d93eca7b1c622da06da2a9273eb437fb2389b6d` |

- **BiRefNet lite** (automatic cutout, "Cut out the subject"): MIT licence (ZhengPeng7/BiRefNet; ONNX export by
  onnx-community). Runs with `onnxruntime`.
- **SAM 2.1 small** (click / box cutout): Apache-2.0 licence (Meta, facebook/sam2.1-hiera-small). Runs with
  `torch` + `transformers` (already needed for transcription); no `torchvision` needed.
- Python package: `onnxruntime` (in `requirements.txt`; tested with 1.32.0, which also pulls in `flatbuffers`).

How they were checked (downloaded 2026-12-11): the two large files against the SHA-256 that Hugging Face lists for
them (the LFS object id); the small JSON files against their git blob SHA-1 from the Hugging Face API. The SHA-256
column above is what to compare after downloading:

校验方法（2026-12-11 下载）：两个大文件对照 Hugging Face 公布的 SHA-256（LFS 对象 id），小的 JSON 文件对照
Hugging Face API 给的 git blob SHA-1。下载后对照上表的 SHA-256 列即可：

```powershell
Get-ChildItem models -Recurse -File -Exclude SOURCES.md | Get-FileHash -Algorithm SHA256 | Format-Table Hash, Path
```
