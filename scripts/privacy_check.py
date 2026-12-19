#!/usr/bin/env python3
"""发布前脱敏闸门：阻止真实会话 key、QQ 号、私聊号、内网地址和密钥进入仓库。"""

from __future__ import annotations

import re
import subprocess
import sys
import hashlib
import zlib
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
TEXT_SUFFIXES = {".py", ".md", ".txt", ".toml", ".html", ".yml", ".yaml", ".json", ".sh", ".ps1", ".cfg", ".ini"}
TEXT_NAMES = {"LICENSE", ".gitignore", ".githooks/pre-push"}

PATTERNS = [
    ('Tavily 或认证头', re.compile(r'(?i)tvly-[\w-]{8,}|bearer\s+[a-z0-9._-]{12,}|(?:[?&](?:token|api_key|secret)=)[a-z0-9._-]{8,}')),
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
            probe = line
            if rel == 'plugin.py' and line.startswith(('_LEGACY_RULES_HASH = ', '_LEGACY_MODEL_HASHES = ')):
                probe = re.sub(r'"[a-f0-9]{64}"', '"digest"', line)
            if pat.search(probe):
                hits.append(f"{rel}:{lineno}: {name}")
        for term in deny:
            if term in line:
                hits.append(f"{rel}:{lineno}: 本地隐私词")
    return hits


def _png_text_chunks(data: bytes) -> str:
    out: list[str] = []
    p = 8
    while p + 8 <= len(data):
        try:
            length = int.from_bytes(data[p:p + 4], "big")
            typ = data[p + 4:p + 8].decode("latin1")
            if typ in ("tEXt", "iTXt", "zTXt", "eXIf"):
                chunk = data[p + 8:p + 8 + length]
                out.append(chunk.decode('utf8', 'replace'))
                if typ == 'zTXt' or (typ == 'iTXt' and chunk.split(b'\0', 1)[1][0] == 1):
                    payload = chunk.split(b'\0', 1)[1]
                    payload = payload[1:] if typ == 'zTXt' else payload[2:].split(b'\0', 2)[2]
                    dec = zlib.decompressobj()
                    out.append(dec.decompress(payload, 1024 * 1024).decode('utf8', 'replace'))
                    if not dec.eof:
                        raise ValueError('invalid metadata')
            p += 12 + length
        except Exception as exc:
            raise ValueError('invalid PNG metadata') from exc
    return "\n".join(out)


def git(*args: str) -> bytes:
    return subprocess.check_output(['git', '-C', str(ROOT), *args], stderr=subprocess.DEVNULL)


def main() -> int:
    deny = _deny_terms()
    errors: list[str] = []
    files = set()
    allowed = set((ROOT / 'scripts/public-files.txt').read_text(encoding='utf8').splitlines())
    def check(rel, data):
        if rel not in allowed or rel.startswith(('plugin_data/', '.privacy-', '.env', 'backups/')):
            errors.append('未列入发布清单的文件（路径省略）')
            return
        sig = (rel, hashlib.sha256(data).digest())
        if sig in files:
            return
        files.add(sig)
        if rel.endswith(('.png','.ttc')):
            if rel.endswith('.png'):
                errors.extend(_scan_text(rel, _png_text_chunks(data), deny))
            if any(term.encode() in data for term in deny) or re.search(rb'onebot_v\d+-|ghp_|github_pat_|tvly-|-----BEGIN ',data,re.I):
                errors.append(rel+': binary privacy hit')
        else:
            errors.extend(_scan_text(rel, data.decode('utf-8-sig'), deny))
    def identity(who):
        if not re.search(r'<[^<> ]+@users\.noreply\.github\.com>', who) or any(x in who for x in deny):
            errors.append('提交身份未使用隐私邮箱或包含敏感词')
    if '--push' in sys.argv:
        commits=set()
        for line in sys.stdin:
            _,local,_,remote=line.split()
            if not local.strip('0'):
                continue
            args=[local,'--not','--remotes'] if not remote.strip('0') else [remote+'..'+local]
            commits.update(git('rev-list',*args).decode().splitlines())
        for rev in commits:
            info=git('show','-s','--format=%an <%ae>%n%cn <%ce>%n%B',rev).decode().split('\n',2)
            identity(info[0]);identity(info[1]);errors.extend(_scan_text('commit',info[2],deny))
            for row in git('ls-tree','-rz',rev).split(b'\0'):
                if not row:continue
                desc,path=row.split(b'\t',1);mode,kind,sha=desc.split()
                if mode not in (b'100644',b'100755') or kind!=b'blob':raise ValueError('non-file')
                check(path.decode(),git('cat-file','blob',sha.decode()))
    else:
        for key in ('GIT_AUTHOR_IDENT','GIT_COMMITTER_IDENT'):identity(git('var',key).decode())
        for row in git('ls-files','-sz').split(b'\0'):
            if not row:continue
            desc,path=row.split(b'\t',1);mode,sha,stage=desc.split()
            if mode not in (b'100644',b'100755') or stage!=b'0':raise ValueError('invalid index')
            check(path.decode(),git('cat-file','blob',sha.decode()))
        for path in git('ls-files','-z','--cached','--others','--exclude-standard').split(b'\0'):
            if not path:continue
            file=ROOT/path.decode()
            if file.is_symlink() or not file.resolve().is_relative_to(ROOT):raise ValueError('unsafe path')
            if file.is_file():check(path.decode(),file.read_bytes())
    if errors:
        print(f"PRIVACY CHECK FAILED — {len(errors)} issue(s):")
        for e in errors[:200]:
            print("  " + e)
        return 1
    print(f"PRIVACY CHECK OK — {len(files)} files scanned; no sensitive ids/keys found")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
