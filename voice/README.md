# The voice part

Turns what you say into words, on this PC, and tells the rest of Baton. It can be run by itself:

```powershell
.venv\Scripts\python -m voice --selftest                  # a few synthesized commands, no microphone
.venv\Scripts\python -m voice --wav some.wav --hints "Save,Cancel"
.venv\Scripts\python -m voice --hotkey "right ctrl"       # live, with your microphone
.venv\Scripts\python -m voice --wakelive 30               # listens for the wake phrase, prints only events and timings
```

`MODELS.md` lists the speech models with their sources and licences. Recognition is offline, and no sound is written to disk.
Speech that is not the wake phrase is dropped and only counted; its words are never logged.

## Who does what

| | Runs on | Job |
| --- | --- | --- |
| Zipformer (`engine.load`) | processor | the live guess in the bubble |
| Parakeet (`quick.py`, `engine.QUICK`) | processor | listens for the wake phrase; reads the request |
| Whisper large-v3-turbo (`engine.Final`), optional | NVIDIA card | reads the request, with Parakeet standing by |

`engine.FINAL` turns a whole clip into words. It has the same three parts whichever model is behind it:
`transcribe(pcm, hints)`, `warm()` and `where`.

- **Normal install, or `speech_model = "processor"`:** Parakeet does everything.
- **With the large model:** `quick.Pair`. The card gets 0.6 s (a little more for a long clip), then Parakeet reads the same clip.
  If Parakeet is sure of itself, its words are used. If not, the card gets until 2.5 s, and until 5 s if the reading makes no
  sense; after that you hear "I didn't catch that". A card whose last read was slow isn't waited for, but still gets every
  request, so it is back in front after its first quick read.
- **`off`:** only the live guess, and no wake phrase.

The log gives the median and slowest wake check for every 25, and names any that took over 0.8 s.

## The wake phrase

webrtcvad picks out speech that starts after at least 0.6 s of quiet. About a second in, Parakeet reads that start. Its search
gets a small head start for the words of the phrase (`quick.LEAN`); if it finds them, it reads once more without the head start,
and a plain reading of some other name (`wake.OTHERS`) overrules it. Then `on_wake()` fires and the request is captured until
`wake_silence` seconds of quiet. If the accurate reading misheard only the call, `wake.tail` keeps its other words.

Any phrase can be set (`wake_phrase`). Each word has to be heard as it is written, apart from the known mishearings of a few
words in `wake.VARIANTS`. Four made-up voices at three speeds, 36 calls each, before the second reading:

| | quiet | with a hum | with other voices, 8 dB lower | with other voices, 4 dB lower |
| --- | --- | --- | --- | --- |
| hey computer (default) | 36 | 36 | 34 | 24 |
| hey claude | 36 | 36 | 31 | 22 |
| hey baton | 36 | 36 | 28 | 13 |
| okay baton | 22 | 22 | 5 | 2 |

Speech that runs on without a pause (music, a video) never counts as a fresh start, so the phrase is missed until there is one.

## When a request ends

With `judge` set, every 0.3 s pause is read and judged. "done" ends the request after 0.36 s of quiet, "open" (a dangling "and",
"put it on the") waits 1.7 s, "unsure" waits `wake_silence` and calls `on_draft(words)` so a model can start early;
`on_undraft()` takes that back if more is said. After an early end, "and ..." within 1.4 s needs no phrase. `ear.floor(seconds)`
opens the same door for any answer. While the key is held, 0.2 s of quiet starts the accurate reading at once; it is thrown away
if more is said.

## Using `Ear`

```python
from voice import Ear

ear = Ear(hotkey="right ctrl", on_press=pause, on_tap=toggle, on_partial=preview, on_final=handle,
          on_cancel=cancel, get_hints=current_labels, wake_phrase="...", on_wake=show_listening)
ear.start()     # returns at once; ear.ready turns True after warm-up
ear.stop()
ear.wait(3)     # before starting the same object again, or leaving
```

- One physical key. The hook consumes the real down, repeats and up; injected keys pass through.
- `on_press` runs on its own thread straight off the hook. All other callbacks run on the speech thread: keep them short.
- `get_hints` returns up to 64 short phrases to lean towards, such as the labels on screen. Act only on finals.
- A silent hold under 250 ms gives `on_tap`. Longer silence, dropped frames and holds over 60 seconds cancel.
- `best_match` returns a position and a similarity, or None for a weak or ambiguous label. Similarity alone never allows an action.

## Checks

`python -m unittest voice.test_voice` needs no microphone and no models. `python -m voice --waketest` plays synthesized scenes
through the microphone callback with the real models, and takes a few minutes of processor time; `--waketest "early,follow"` runs
only the scenes whose names contain those words. `python -m voice.benchmark` measures the delays.
