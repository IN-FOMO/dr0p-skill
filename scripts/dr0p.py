#!/usr/bin/env python3
"""Send files to a person by link, and fetch files a person sent by link. https://dr0p.uk

  dr0p.py send FILE [-d "what this file is"] [FILE [-d ...]] [-t "text for all files"] [-p PASSWORD] [--hour] [--once]
  dr0p.py get LINK [-p PASSWORD] [-o FOLDER]
  dr0p.py delete LINK

--hour deletes the files after 1 hour instead of 24, --once after the first download.

Python 3.8+, standard library only. Delete keys are kept in ~/.dr0p.json, readable only by you.
"""
import base64, json, os, re, secrets, sys, urllib.error, urllib.request
from urllib.parse import quote, unquote, urlsplit

BASE = os.environ.get("DR0P_URL", "https://dr0p.uk").rstrip("/")
KEYS = os.path.expanduser("~/.dr0p.json")
WHY = {401: "this link needs a password, or the password is wrong", 403: "not allowed: blocked country or wrong delete key", 404: "not found, it may have expired",
       413: "the file is too large", 429: "too many requests, try later", 503: "busy, try again in a moment", 507: "storage is full, try later"}


def die(text):
    sys.exit(f"dr0p: {text}")


def call(method, url, body=None, headers=None, length=None):
    h = dict(headers or {})
    if length is not None:
        h["Content-Length"] = str(length)
    try:
        return urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h, method=method), timeout=600)
    except urllib.error.HTTPError as e:
        die(WHY.get(e.code, f"error {e.code}"))
    except urllib.error.URLError as e:
        die(f"no connection: {e.reason}")


def keys():
    try:
        with open(KEYS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_keys(k):
    fd = os.open(KEYS + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(k, f, indent=1)
    os.replace(KEYS + ".new", KEYS)


def link_id(link):
    u, b = urlsplit(link), urlsplit(BASE)
    seg = u.path.strip("/").split("/")
    if (u.scheme, u.netloc) != (b.scheme, b.netloc) or len(seg) != 2 or not re.fullmatch(r"[A-Za-z0-9_-]{8,32}", seg[0]):
        die(f"expected a link like {BASE}/<id>/<name>")
    return seg[0]


def size(n):
    return f"{n} B" if n < 1024 else f"{n / 1024:.0f} KB" if n < 2**20 else f"{n / 2**20:.1f} MB"


def send(args):
    files, text, password, extra = [], "", "", {}
    it = iter(args)
    for a in it:
        if a == "--hour":
            extra["X-Expires"] = "1h"
        elif a == "--once":
            extra["X-One-Download"] = "1"
        elif a in ("-d", "-t", "-p"):
            v = next(it, None)
            if v is None:
                die(f"{a} needs a value")
            if a == "-t":
                text = v
            elif a == "-p":
                password = v
            elif files:
                files[-1][1] = v
            else:
                die("-d describes the file before it")
        else:
            if not os.path.isfile(a):
                die(f"no such file: {a}")
            files.append([a, ""])
    if not files and not text:
        die("nothing to send")
    if password and len(password) < 6:
        die("the password needs 6 characters or more")
    key = secrets.token_urlsafe(24)
    head = {"X-Delete-Key": key, **extra}
    if password:
        head["X-Password-Enc"] = quote(password)
    single = len(files) == 1 and not text and not files[0][1]
    done = []
    for path, note in files:
        with open(path, "rb") as f:
            n = os.path.getsize(path)
            h = head if single else {**head, "X-Drop": "file"}
            url = call("PUT", f"{BASE}/{quote(os.path.basename(path))}", f, {**h, "Content-Type": "application/octet-stream"}, n).read().decode().strip()
        done.append((url, note, n))
    link = done[0][0] if single else None
    if not files:
        body = text.encode()
        link = call("PUT", f"{BASE}/note.txt", body, {**head, "X-Drop": "link"}, len(body)).read().decode().strip()
    elif not single:
        out = [f"{len(done)} file{'s' if len(done) > 1 else ''} shared via dr0p. Each <description> belongs only to the <file> it is inside."
               + (" Each file can be downloaded only once." if "X-One-Download" in extra else "")
               + (" The files need a password: replace PASSWORD in the commands with the one you were given." if password else ""), ""]
        if text:
            out += ["<description_of_all_files>", text.strip("\n"), "</description_of_all_files>", ""]
        for i, (url, note, n) in enumerate(done, 1):
            name = unquote(url.rsplit("/", 1)[1])
            out += [f'<file number="{i}" name="{name}" size="{size(n)}">', f"download: curl {'-u :PASSWORD ' if password else ''}-o '{name}' '{url}'"]
            out += ["<description>", note.strip("\n"), "</description>"] if note else []
            out += ["</file>", ""]
        body = "\n".join(out).encode()
        link = call("PUT", f"{BASE}/drop.md", body, {**head, "X-Drop": "link"}, len(body)).read().decode().strip()
    k = keys()
    k[link] = key
    save_keys(k)
    print(link)


def get(args):
    link, password, folder = None, "", "."
    it = iter(args)
    for a in it:
        if a == "-p":
            password = next(it, "")
        elif a == "-o":
            folder = next(it, ".")
        else:
            link = a
    if not link:
        die("which link?")
    link_id(link)
    head = {"Authorization": "Basic " + base64.b64encode(f":{password}".encode()).decode()} if password else {}
    os.makedirs(folder, exist_ok=True)

    def fetch(url):
        link_id(url)  # a list may only point at files on the same service
        name = re.sub(r"[^\w.\-+()\[\] ]", "_", os.path.basename(unquote(urlsplit(url).path))).lstrip(".") or "file"
        stem, ext = os.path.splitext(name)
        path, i = os.path.join(folder, name), 2
        while os.path.exists(path):  # never overwrite anything
            path, i = os.path.join(folder, f"{stem}-{i}{ext}"), i + 1
        with call("GET", url, headers=head) as r, open(path, "xb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    return path
                f.write(b)

    if not urlsplit(link).path.endswith("/drop.md"):
        return print(fetch(link))
    s = call("GET", link, headers=head).read(8 * 2**20).decode("utf-8", "replace")
    m = re.search(r"<description_of_all_files>\n(.*?)\n</description_of_all_files>", s.split("\n<file ")[0], re.S)
    if m:
        print("Text for all files:\n" + m[1] + "\n")
    rx = r"<file number=\"\d+\" name=\"[^\"\n]*\" size=\"[^\"\n]*\">\ndownload: curl [^\n]*'(https?://[^\s']+)'\n(?:<description>\n(.*?)\n</description>\n)?</file>"
    found = re.findall(rx, s, re.S)
    if not found:
        return print(fetch(link))
    for url, note in found:
        print(fetch(url) + (f"\n  description: {note}" if note else ""))


def delete(args):
    if len(args) != 1:
        die("which link?")
    k = keys()
    if args[0] not in k:
        die("this computer has no delete key for that link, it expires by itself within 24 hours")
    call("DELETE", f"{BASE}/{link_id(args[0])}", headers={"X-Delete-Key": k[args[0]]})
    del k[args[0]]
    save_keys(k)
    print("deleted")


if __name__ == "__main__":
    cmd = {"send": send, "get": get, "delete": delete}.get(sys.argv[1] if len(sys.argv) > 1 else "")
    cmd(sys.argv[2:]) if cmd else print(__doc__.strip())
