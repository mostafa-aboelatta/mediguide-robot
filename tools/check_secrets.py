"""Search the files AND the whole git history for secrets, before a push. Prints names and lines, never values.

    python tools/check_secrets.py --env path/to/.env            the private repository
    python tools/check_secrets.py --env path/to/.env --public   also addresses, emails and personal paths
        --words "text one,text two"                             also these words (for example a Wi-Fi name)

--env gives the real keys, so the tool can look for exactly those values and not only for things that look
like keys. It looks inside .pptx, .docx and .zip files too. Exit code 0 = CLEAN, 1 = something was found.
"""
import argparse
import io
import os
import re
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAD_NAMES = re.compile(r"(^|/)(\.env|nurses\.(json|txt)|[^/]*\.(pem|key|p12|pfx)|id_(rsa|ed25519)[^/]*|"
                       r"(debug_)?logs/.*|checkins\.jsonl|emergenc[^/]*\.jsonl)$", re.I)
PATTERNS = {
    "Google key": rb"AIza[0-9A-Za-z_\-]{30,}", "Groq key": rb"gsk_[0-9A-Za-z]{20,}",
    "OpenAI or Anthropic key": rb"\bsk-[0-9A-Za-z_\-]{20,}", "GitHub token": rb"\b(gh[pousr]_[0-9A-Za-z]{30,}|github_pat_\w{30,})",
    "AWS key": rb"\bAKIA[0-9A-Z]{16}\b", "private key": rb"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "password in a web address": rb"https?://[^/\s:@\"']+:[^/\s:@\"']+@",
    "token in a web address": rb"[?&](token|key|api_key)=[0-9A-Za-z_\-]{12,}",
}
PUBLIC = {
    "address on the local network": rb"\b(192\.168\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b",
    "email": rb"[A-Za-z0-9._%+\-]+@(gmail|outlook|hotmail|yahoo|icloud)\.com",
    "personal folder": rb"[A-Za-z]:[\\/]+Users[\\/]+[A-Za-z0-9._\-]+",
    "phone number": rb"\+20\d{9,10}\b|\b01[0125]\d{8}\b",
}


def git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, check=True).stdout


def real_values(path):
    """The secret values in .env (names with KEY, TOKEN, SECRET or PASSWORD). Kept in memory only."""
    found = {}
    for line in open(path, encoding="utf-8"):
        m = re.match(r"\s*#?\s*([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)[A-Z0-9_]*)\s*=\s*(\S+)", line)
        for i, value in enumerate(re.split(r"[,\"']+", m[2]) if m else []):
            if len(value) >= 8:
                found[f"real value of {m[1]}"] = re.escape(value.encode())
    return found


def parts(name, data):
    """The file itself, and the files inside it if it is an Office file or a zip."""
    yield name, data
    if name.lower().endswith((".pptx", ".docx", ".xlsx", ".zip")):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for inner in z.namelist():
                    yield f"{name} > {inner}", z.read(inner)
        except zipfile.BadZipFile:
            pass


def scan(name, data, rules, where, hits):
    if BAD_NAMES.search(name):
        hits.append(f"{where}: {name}: this file must never be in git")
    for part, content in parts(name, data):
        for rule, rx in rules.items():
            for m in rx.finditer(content):
                hits.append(f"{where}: {part}:{content.count(10, 0, m.start()) + 1}: {rule}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--env")
    ap.add_argument("--public", action="store_true")
    ap.add_argument("--words", default="")
    args = ap.parse_args()
    rules = dict(PATTERNS)
    if args.public:
        rules.update(PUBLIC)
    exact = real_values(args.env) if args.env else {}
    rules.update(exact)
    for i, word in enumerate(w.strip() for w in args.words.split(",") if w.strip()):
        rules[f"forbidden word {i + 1}"] = re.escape(word.encode())
    rules = {k: re.compile(v, re.I if k.startswith("forbidden") else 0) for k, v in rules.items()}
    hits = []
    now = [n for n in git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0") if n]
    for name in now:
        path = os.path.join(ROOT, name)
        if os.path.isfile(path):
            with open(path, "rb") as f:
                scan(name, f.read(), rules, "files", hits)
    blobs = {}
    for line in git("rev-list", "--all", "--objects").decode().splitlines():
        sha, _, name = line.partition(" ")
        if name:
            blobs.setdefault((sha, name), None)
    kinds = subprocess.run(["git", "-C", ROOT, "cat-file", "--batch"], capture_output=True, check=True,
                           input="\n".join(sha for sha, _ in blobs).encode() + b"\n").stdout
    at, old = 0, 0
    for sha, name in blobs:
        end = kinds.index(b"\n", at)
        _, kind, size = kinds[at:end].split()
        data, at = kinds[end + 1:end + 1 + int(size)], end + 2 + int(size)
        if kind == b"blob":
            old += 1
            scan(name, data, rules, "history " + sha[:7], hits)
    text = git("log", "--all", "--format=%B")
    scan("(commit messages)", text, rules, "history", hits)
    print(f"checked {len(now)} files, {old} saved versions in the history and all commit messages")
    print(f"looked for {len(exact)} real secret values and {len(rules) - len(exact)} kinds of pattern")
    if not args.env:
        print("NOTE: without --env the real key values were not searched")
    for h in sorted(set(hits)):
        print("FOUND", h)
    print("CLEAN" if not hits else f"{len(set(hits))} finding(s): do not push yet")
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    main()
