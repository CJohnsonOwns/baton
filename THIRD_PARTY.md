# Other people's work in Baton

Baton itself is under GPL-3.0 (see `LICENSE`). Nothing below is stored in this repository: `pip`, `npm` and
`python -m voice.weights` fetch it from its own makers when you install. Each part keeps its own licence. If you hand out a
copy of Baton with these parts inside, their licence texts have to go with it.

## Speech models

| Model | By | Licence |
| --- | --- | --- |
| [Parakeet TDT 0.6b v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2), as [int8 ONNX files](https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8) | NVIDIA; converted by the sherpa-onnx project | CC-BY-4.0 |
| [Streaming Zipformer, English, 2023-06-26](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26) | The k2-fsa / icefall authors; converted by the sherpa-onnx project | Apache-2.0 |
| Optional: [Whisper large-v3-turbo](https://huggingface.co/openai/whisper-large-v3-turbo), as [CTranslate2 files](https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo) | OpenAI; converted by Mobius Labs | MIT |

The credit CC-BY-4.0 asks for. Keep it wherever your copy lists its parts:

> Speech recognition: Parakeet TDT 0.6b v2 by NVIDIA, licensed under CC-BY-4.0
> (https://creativecommons.org/licenses/by/4.0/). Converted to ONNX and int8 by the sherpa-onnx project.
> NVIDIA does not endorse Baton.

## Python packages

What `requirements.txt` and `voice/requirements.txt` install, with what those bring along.

| Licence | Packages |
| --- | --- |
| MIT | annotated-types, anyio, attrs, comtypes, docstring-parser, h11, jiter, jsonschema, jsonschema-specifications, mcp, mcp-types, pydantic, pydantic-core, PyJWT, RapidFuzz, referencing, rpds-py, sounddevice (with PortAudio, MIT), truststore, typing-inspection, webrtcvad-wheels, winrt-runtime and the winrt-Windows packages |
| MIT-0 | cffi |
| MIT-CMU | Pillow |
| BSD-3-Clause | click, httpcore2, httpx2, idna, numpy (parts under other open licences, listed in the package), pycparser, soundfile, sse-starlette, starlette, uvicorn, websockets |
| Apache-2.0 | anthropic, openai, opentelemetry-api, python-multipart, sentencepiece, sherpa-onnx, sherpa-onnx-core (with ONNX Runtime, MIT) |
| Apache-2.0 or BSD-3-Clause | cryptography |
| Apache-2.0 or MIT | sniffio |
| PSF-2.0 | pywin32, typing-extensions |
| LGPL-2.1-or-later | soxr; libsndfile, which comes inside soundfile |

## The on-screen layer

[Electron](https://github.com/electron/electron) is MIT and contains Chromium and Node.js, whose notices come with it in
`overlay/node_modules/electron/dist/LICENSES.chromium.html`.

## Optional, and not open source

`requirements-nvidia.txt` lets the large speech model use an NVIDIA graphics card. You install it yourself.

| Package | Licence |
| --- | --- |
| faster-whisper, and the CTranslate2 it brings | MIT |
| nvidia-cublas-cu12, nvidia-cudnn-cu12 | NVIDIA's own terms: the [CUDA licence](https://docs.nvidia.com/cuda/eula/index.html) and the [cuDNN licence](https://docs.nvidia.com/cudnn/latest/reference/eula.md). Not open source, and not part of Baton. |
