"""Explicit one-time installation. The daemon never downloads anything.

    python -m voice.weights             the two models everybody needs; they run on the processor
    python -m voice.weights --large     also the large one, for an NVIDIA card (see requirements-nvidia.txt)

The small live model shows words in the bubble while you talk. The quick one listens for the wake phrase and reads
what you asked for. The large one reads it more accurately still. MODELS.md has every model's source and licence.
Every file is pinned to one revision and checked against its SHA-256.
"""
import sys
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "model"
QUICK = Path(__file__).resolve().parent / "model-quick"
LARGE = Path(__file__).resolve().parent / "model-whisper"
BASE = ("https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26"
        "/resolve/672fbf1b30579d6585301139bb363f42a0ad4a24/")
SUFFIX = "-epoch-99-avg-1-chunk-16-left-128.int8.onnx"
HASHES = {
    "tokens.txt": "49e3c2646595fd907228b3c6787069658f67b17377c60aeb8619c4551b2316fb",
    "encoder" + SUFFIX: "563fde436d16cf7607cf408cd6b30909819d03162652ef389c2450ced3f45ac1",
    "decoder" + SUFFIX: "98da299f471e38bb4e1a8df579b8cc9122d6039576a77e357b3c60f17dd83b02",
    "joiner" + SUFFIX: "d944208d660d67c8d72cd2acaeac971fa5ceb8c80e76c1968148846fedd6e297",
    "bpe.model": "c53433de083c4a6ad12d034550ef22de68cec62c4f58932a7b6b8b2f1e743fa5",
    "bpe.vocab": "f191a4935f668fa8cd8e607bcd378404f948321cd3134a5ea13d324ba921673d",
}
QUICK_BASE = ("https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
              "/resolve/84b478d541cdbf0c296a7ab5f1e20a6f8f998114/")
QUICK_HASHES = {
    "tokens.txt": "ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d",
    "encoder.int8.onnx": "92a10bd9c23936ea0566c29f963bc57c2a5df4261b6a8921c39abea66557ca8b",
    "decoder.int8.onnx": "4d097bae3bac5c96018d5293ba39f1b657296102b142affda40378f38b020f41",
    "joiner.int8.onnx": "77a29f3e5ac7d37074e0af465391b80f314015d5b97f0f90c6c7767f1d56f428",
    "bpe.vocab": "af7b753bf8fc25c3afcd9df0b5072ff058553e77de865bf1d3bd8648b8f2b015",      # made here from tokens.txt
}
LARGE_BASE = ("https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo"
              "/resolve/0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf/")
LARGE_HASHES = {
    "config.json": "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e",
    "model.bin": "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da",
    "preprocessor_config.json": "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711",
    "tokenizer.json": "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd",
    "vocabulary.json": "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1",
}


@dataclass(frozen=True)
class Kit:
    name: str
    size: str
    root: Path
    base: str
    hashes: dict


LIVE_KIT = Kit("the small live model", "about 70 MB", ROOT, BASE, HASHES)
QUICK_KIT = Kit("the quick model", "about 660 MB", QUICK, QUICK_BASE, QUICK_HASHES)
LARGE_KIT = Kit("the large model", "about 1.6 GB", LARGE, LARGE_BASE, LARGE_HASHES)


def valid(path: Path, expected: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest() == expected


def check(kit: Kit = LIVE_KIT):
    for name, digest in kit.hashes.items():
        if not valid(kit.root / name, digest):
            raise RuntimeError(f"Missing or damaged {name}. Run python -m voice.weights")


def _vocab(kit: Kit) -> str:
    """The word pieces with their scores, as sherpa-onnx wants them for leaning towards a phrase."""
    if kit is QUICK_KIT:                        # no scores are published: the pieces are numbered in order of merit
        rows = [line.rsplit(" ", 1) for line in (kit.root / "tokens.txt").read_text(encoding="utf8").splitlines()]
        return "".join(f"{piece}\t{-int(i)}\n" for piece, i in rows if piece != "<blk>")
    import sentencepiece
    s = sentencepiece.SentencePieceProcessor(model_file=str(kit.root / "bpe.model"))
    return "".join(f"{s.id_to_piece(i)}\t{s.get_score(i)}\n" for i in range(len(s)))


def install(kit: Kit = LIVE_KIT):
    import ssl
    from shutil import copyfileobj
    from urllib.request import urlopen

    import truststore

    # Windows itself checks the certificate. Python's own list is empty of some issuers on a PC that has never met them.
    tls = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    kit.root.mkdir(exist_ok=True)
    for name, digest in kit.hashes.items():
        dest = kit.root / name
        if valid(dest, digest):
            continue
        print(f"Installing {name} ({kit.name}, {kit.size} in all)", flush=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            if name == "bpe.vocab":
                tmp.write_text(_vocab(kit), encoding="utf8", newline="\n")
            else:
                with urlopen(kit.base + name, timeout=60, context=tls) as response, tmp.open("wb") as f:
                    copyfileobj(response, f, 1 << 20)
            if not valid(tmp, digest):
                raise RuntimeError(f"Checksum mismatch for {name}")
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
    check(kit)
    print(f"Verified: {kit.name}.")


if __name__ == "__main__":
    install(LIVE_KIT)
    install(QUICK_KIT)
    if "--large" in sys.argv[1:]:
        install(LARGE_KIT)
