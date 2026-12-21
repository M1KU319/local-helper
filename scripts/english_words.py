"""生成英文常用词表 local_helper/rules/english.txt（换代号时认“常用词”用，pseudonym.py 的 _en_common）。

来源：本机 Ollama 里向量模型 qwen3-embedding:0.6b 的分词表（Qwen3 的 BPE 词表，Apache-2.0）。BPE 按出现的多少一步步合并，
越常见的词编号越小；一个英文词能整个是一个词元（前面带空格，小写或首字母大写），编号又在 RANK 以内，就算常用词
（park、green、royal 算；marigold、kestrel、willow 不算）。只读 GGUF 文件头里的词表，不加载模型。

python scripts/english_words.py
"""

import json
import struct
from pathlib import Path

MODEL = Path.home() / ".ollama/models/manifests/registry.ollama.ai/library/qwen3-embedding/0.6b"
BLOBS = Path.home() / ".ollama/models/blobs"
OUT = Path(__file__).resolve().parent.parent / "local_helper/rules/english.txt"
RANK = 30000
_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


def tokens(path: Path) -> list[str]:
    """GGUF 文件头里的 tokenizer.ggml.tokens。"""
    with path.open("rb") as f:
        assert f.read(4) == b"GGUF"
        f.read(4)
        _, count = struct.unpack("<QQ", f.read(16))

        def text() -> str:
            n, = struct.unpack("<Q", f.read(8))
            return f.read(n).decode("utf-8", "replace")
        for _ in range(count):
            name, kind = text(), struct.unpack("<I", f.read(4))[0]
            if kind == 8:
                text()
            elif kind == 9:
                item, n = struct.unpack("<I", f.read(4))[0], struct.unpack("<Q", f.read(8))[0]
                if item != 8:
                    f.read(_SIZES[item] * n)
                    continue
                values = [text() for _ in range(n)]
                if name == "tokenizer.ggml.tokens":
                    return values
            else:
                f.read(_SIZES[kind])
    raise ValueError(f"{path} 里没有词表")


def main() -> None:
    layer = next(x for x in json.loads(MODEL.read_text())["layers"] if x["mediaType"] == "application/vnd.ollama.image.model")
    rank: dict[str, int] = {}
    for i, t in enumerate(tokens(BLOBS / layer["digest"].replace(":", "-"))):
        w = t[1:]
        if t.startswith("Ġ") and w.isascii() and w.isalpha() and (w.islower() or w.istitle()):
            rank.setdefault(w.lower(), i)
    words = sorted((w for w, i in rank.items() if i < RANK), key=rank.get)
    OUT.write_text(f"# 英文常用词：qwen3-embedding:0.6b 分词表里编号 {RANK} 以内的整词，按编号排；scripts/english_words.py 生成\n"
                   + "\n".join(words) + "\n", encoding="utf-8")
    print(f"{len(words)} 个词 → {OUT}")


if __name__ == "__main__":
    main()
