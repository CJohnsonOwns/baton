# The speech models

All of them run on your PC. Nothing you say leaves it as sound.

| Model | What it does | Files (pinned revision) | Licence |
| --- | --- | --- | --- |
| **Streaming Zipformer, English** (int8, 70 MB, processor) | The words in the bubble while you talk. Only a guess: nothing is done on it. | [csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26) at `672fbf1b` | Apache-2.0 |
| **Parakeet TDT 0.6b v2** (int8, 660 MB, processor) | Listens for the wake phrase and reads what you asked for. | [csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8](https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8) at `84b478d5`, from [nvidia/parakeet-tdt-0.6b-v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2) | CC-BY-4.0, with credit to NVIDIA (`THIRD_PARTY.md` has the words) |
| **Whisper large-v3-turbo** (float16, 1.6 GB, NVIDIA card), optional | Reads what you asked for a little more accurately, whenever the card is free. | [mobiuslabsgmbh/faster-whisper-large-v3-turbo](https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo) at `0a363e91`, from [openai/whisper-large-v3-turbo](https://huggingface.co/openai/whisper-large-v3-turbo) | MIT |

`python -m voice.weights` fetches the first two once and checks every file against its SHA-256; with `--large` the third as
well. Baton itself never downloads anything. For the third, install `requirements-nvidia.txt` first.
