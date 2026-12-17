#!/usr/bin/env python3
"""发布前脱敏闸门：阻止真实会话 key、QQ 号、私聊号、内网地址和密钥进入仓库。"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
TEXT_SUFFIXES = {".py", ".md", ".txt", ".toml", ".html", ".yml", ".yaml", ".json", ".sh", ".ps1", ".cfg", ".ini"}
TEXT_NAMES = {"LICENSE", ".gitignore", ".githooks/pre-push"}

PATTERNS = [
    ("onebot 会话 key", re.compile(r"onebot_v\d+-(?:group|private)_\d+", re.I)),
    ("[@id:QQ] 提及标记", re.compile(r"\[@id:\d+(?:;nickname:[^\]]*)?@\]")),
    ("私网 IPv4", re.compile(r"\b(?:10\.\d{1,3}|127\.\d{1,3}|192\.168\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3})\.\d{1,3}\b")),
    ("本机用户目录", re.compile(r"(?i)(?:[A-Z]:\\Users\\|file:///[A-Za-z]:/Users/|/home/[A-Za-z0-9._-]+/)")),
    ("疑似 QQ/群号（独立 7-12 位数字）", re.compile(r"(?<!\d)\d{7,12}(?!\d)")),
    ("邮箱", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("常见密钥/私钥", re.compile(r"(?i)(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{10,}|-----BEGIN (?:RSA |OPENSSH )?PRIVATE KEY-----|X-API-Key\s*:)")),
    ("token/密码赋值", re.compile(r"(?i)\b(?:access_token|api_key|apikey|password|passwd|secret)\b\s*[:=]\s*['\"]?(?!\"|'|$|\s)[A-Za-z0-9_\-]{12,}")),
]


def _files() -> list[Path]:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]
    return [ROOT / line.strip() for line in out.splitlines() if line.strip()]


def _deny_terms() -> list[str]:
    terms: list[str] = []
    p = ROOT / ".privacy-denylist.txt"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                terms.append(line)
    return terms


def _scan_text(rel: str, text: str, deny: list[str]) -> list[str]:
    hits: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, pat in PATTERNS:
            if pat.search(line):
                hits.append(f"{rel}:{lineno}: {name}: {line.strip()[:180]}")
        for term in deny:
            if term in line:
                hits.append(f"{rel}:{lineno}: 本地 denylist: {term[:40]}")
    return hits


def _png_text_chunks(data: bytes) -> str:
    out: list[str] = []
    p = 8
    while p + 8 <= len(data):
        try:
            length = int.from_bytes(data[p:p + 4], "big")
            typ = data[p + 4:p + 8].decode("latin1")
            if typ in ("tEXt", "iTXt", "zTXt"):
                out.append(data[p + 8:p + 8 + min(length, 2000)].decode("utf-8", "replace"))
            p += 12 + length
        except Exception:
            break
    return "\n".join(out)


def main() -> int:
    deny = _deny_terms()
    errors: list[str] = []
    files = [p for p in _files() if p.exists() and p.is_file()]
    for p in files:
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        if rel in TEXT_NAMES or p.suffix.lower() in TEXT_SUFFIXES:
            try:
                txt = p.read_text(encoding="utf-8-sig")
            except Exception:
                continue
            errors.extend(_scan_text(rel, txt, deny))
        elif p.suffix.lower() == ".png":
            txt = _png_text_chunks(p.read_bytes())
            if txt.strip():
                errors.extend(_scan_text(rel + " PNG metadata", txt, deny))
        else:
            # 字体等非文本资源只做少量 ASCII token 的原始字节检查，避免
            # 对字体二进制做任意数字匹配造成误报。
            b = p.read_bytes()
            for token in (b"onebot_v11-", b"[@id:", b"ghp_", b"github_pat_", b"-----BEGIN "):
                if token.lower() in b.lower():
                    errors.append(f"{rel}: 二进制资源命中 {token.decode('latin1')!r}")
            for term in deny:
                if term.encode("utf-8") in b:
                    errors.append(f"{rel}: 二进制资源命中本地 denylist")
    if errors:
        print(f"PRIVACY CHECK FAILED — {len(errors)} issue(s):")
        for e in errors[:200]:
            print("  " + e)
        return 1
    print(f"PRIVACY CHECK OK — {len(files)} files scanned; no sensitive ids/keys found")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
