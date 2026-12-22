#!/usr/bin/env python3
"""Send files to a person by link, and fetch files a person sent by link. https://dr0p.uk

  dr0p.py send FILE [-d "what this file is"] [FILE [-d ...]] [-t "text for all files"] [-p PASSWORD] [-e]
  dr0p.py get LINK [-p PASSWORD] [-o FOLDER]
  dr0p.py delete LINK

-e encrypts everything on this computer before sending. The key is the part of the link after "#", so always quote such links.

Python 3.8+, standard library only; encrypted links also need the openssl command. Delete keys are kept in ~/.dr0p.json, readable only by you.
"""
import base64, hashlib, hmac, io, json, os, re, secrets, shutil, subprocess, sys, tempfile, threading, urllib.error, urllib.request
from urllib.parse import quote, unquote, urlsplit

BASE = os.environ.get("DR0P_URL", "https://dr0p.uk").rstrip("/")
KEYS = os.path.expanduser("~/.dr0p.json")
WHY = {401: "this link needs a password, or the password is wrong", 403: "not allowed: blocked country or wrong delete key", 404: "not found, it may have expired",
       413: "the file is too large", 429: "too many requests, try later", 503: "busy, try again in a moment", 507: "storage is full, try later"}


def die(text):
    sys.exit(f"dr0p: {text}")


def call(method, url, body=None, headers=None, length=None, missing_ok=False):
    h = dict(headers or {})
    if length is not None:
        h["Content-Length"] = str(length)
    try:
        return urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h, method=method), timeout=600)
    except urllib.error.HTTPError as e:
        if missing_ok and e.code == 404:
            return None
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


# ---- end-to-end encryption, format 1, the same as https://dr0p.uk/e2e.js ----
MAGIC, CHUNK, TAG = b"DR0PE2E1", 4 << 20, 32


def file_keys(key, salt):
    prk, out, t = hmac.new(salt, key, hashlib.sha256).digest(), b"", b""
    for i in (1, 2):
        t = hmac.new(prk, t + b"dr0p-e2e-1" + bytes([i]), hashlib.sha256).digest()
        out += t
    return out[:32], out[32:]


def tag(mac, n, last, data):
    h = hmac.new(mac, n.to_bytes(8, "big") + bytes([last]), hashlib.sha256)
    h.update(data)
    return h.digest()


def aes_ctr(key):
    """openssl as a pipe; in CTR mode encrypting and decrypting are the same"""
    if not shutil.which("openssl"):
        die("encrypted links need the openssl command")
    return subprocess.Popen(["openssl", "enc", "-aes-256-ctr", "-nosalt", "-K", key.hex(), "-iv", "0" * 32], stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def through(proc, chunks, sink):
    """feed chunks to the pipe while reading it, so neither side can block"""
    err = []

    def feed():
        try:
            for c in chunks:
                proc.stdin.write(c)
        except BaseException as e:
            err.append(e)
        finally:
            proc.stdin.close()
    t = threading.Thread(target=feed)
    t.start()
    while True:
        b = proc.stdout.read(CHUNK)
        if not b:
            break
        sink(b)
    t.join()
    if err:
        raise err[0]
    if proc.wait():
        die("openssl failed")


def encrypt(key, src, dst):
    salt = secrets.token_bytes(16)
    enc, mac = file_keys(key, salt)
    dst.write(MAGIC + salt)
    held, n = [b""], [0]  # one chunk is held back, because the last one is marked

    def sink(b):
        data = held[0] + b
        while len(data) > CHUNK:
            c, data = data[:CHUNK], data[CHUNK:]
            dst.write(c + tag(mac, n[0], 0, c))
            n[0] += 1
        held[0] = data
    through(aes_ctr(enc), iter(lambda: src.read(CHUNK), b""), sink)
    dst.write(held[0] + tag(mac, n[0], 1, held[0]))


def decrypt(key, src, dst):
    head = src.read(24)
    if len(head) < 24 or head[:8] != MAGIC:
        die("this is not a dr0p encrypted file, or it is damaged")
    enc, mac = file_keys(key, head[8:])

    def full(size):
        b = b""
        while len(b) < size:
            x = src.read(size - len(b))
            if not x:
                break
            b += x
        return b

    def checked():  # nothing is decrypted before its tag is verified
        n, block = 0, full(CHUNK + TAG)
        while True:
            after = full(CHUNK + TAG) if len(block) == CHUNK + TAG else b""
            c, t = block[:-TAG], block[-TAG:]
            if len(block) < TAG or not hmac.compare_digest(t, tag(mac, n, int(not after), c)):
                raise ValueError("wrong key, or the file is damaged" if n == 0 else "the file is damaged")
            yield c
            if not after:
                return
            n, block = n + 1, after
    try:
        through(aes_ctr(enc), checked(), dst.write)
    except ValueError as e:
        die(str(e))


def link_key(link):
    k = urlsplit(link).fragment
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", k):
        die("this link is encrypted and its key is missing: use the full link in quotes, with everything after #")
    return base64.urlsafe_b64decode(k + "=")


def link_id(link):
    u, b = urlsplit(link), urlsplit(BASE)
    seg = u.path.strip("/").split("/")
    if (u.scheme, u.netloc) != (b.scheme, b.netloc) or len(seg) != 2 or not re.fullmatch(r"[A-Za-z0-9_-]{8,32}", seg[0]):
        die(f"expected a link like {BASE}/<id>/<name>")
    return seg[0]


def size(n):
    return f"{n} B" if n < 1024 else f"{n / 1024:.0f} KB" if n < 2**20 else f"{n / 2**20:.1f} MB"


def send(args):
    files, text, password, secret = [], "", "", None
    it = iter(args)
    for a in it:
        if a == "-e":
            secret = secrets.token_bytes(32)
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
    head = {"X-Delete-Key": key}
    if password:
        head["X-Password-Enc"] = quote(password)
    if secret:
        return send_secret(files, text, password, secret, key)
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


def send_secret(files, text, password, secret, key):
    head, ids, out = {"X-Delete-Key": key}, [], []

    def put(src, name, kind):
        with tempfile.TemporaryFile() as tmp:
            encrypt(secret, src, tmp)
            n = tmp.tell()
            tmp.seek(0)
            url = call("PUT", f"{BASE}/{name}", tmp, {**head, "X-Drop": kind, "Content-Type": "application/octet-stream"}, n).read().decode().strip()
        ids.append(link_id(url))
        return url
    for path, note in files:
        with open(path, "rb") as f:
            put(f, "file.e2e", "file")
        out.append({"name": os.path.basename(path), "size": os.path.getsize(path), "desc": note, "id": ids[-1]})
    url = put(io.BytesIO(json.dumps({"v": 1, "text": text, "files": out}, ensure_ascii=False).encode()), "drop.e2e", "link")
    if password:
        body = json.dumps(ids).encode()
        call("POST", f"{BASE}/lock", body, {**head, "X-Password-Enc": quote(password)}, len(body))
    k = keys()
    k[url] = {"key": key, "ids": ids}  # without the part after "#": the encryption key is not stored
    save_keys(k)
    print(f"{url}#{base64.urlsafe_b64encode(secret).decode().rstrip('=')}")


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

    def free(name):
        name = re.sub(r"[^\w.\-+()\[\] ]", "_", os.path.basename(name.replace("\\", "/"))).lstrip(".")[:150] or "file"
        stem, ext = os.path.splitext(name)
        path, i = os.path.join(folder, name), 2
        while os.path.exists(path):  # never overwrite anything
            path, i = os.path.join(folder, f"{stem}-{i}{ext}"), i + 1
        return path

    if urlsplit(link).path.endswith("/drop.e2e"):
        secret, plain = link_key(link), io.BytesIO()
        decrypt(secret, call("GET", link.split("#")[0] + "?raw", headers=head), plain)
        try:
            d = json.loads(plain.getvalue())
            files = [(str(f["name"]), str(f.get("desc") or ""), link_id(f"{BASE}/{f['id']}/file.e2e")) for f in d["files"]]
        except (ValueError, KeyError, TypeError):
            die("the list of files is damaged")
        if d.get("text"):
            print(("Text for all files:\n" if files else "") + str(d["text"]) + "\n")
        for name, note, i in files:
            path = free(name)
            tmp = tempfile.NamedTemporaryFile(dir=folder, prefix=".dr0p-", delete=False)
            try:
                with tmp:
                    decrypt(secret, call("GET", f"{BASE}/{i}/file.e2e", headers=head), tmp)
                os.chmod(tmp.name, 0o644)
                os.rename(tmp.name, path)
            except BaseException:
                os.unlink(tmp.name)
                raise
            print(path + (f"\n  description: {note}" if note else ""))
        return

    def fetch(url):
        link_id(url)  # a list may only point at files on the same service
        path = free(unquote(urlsplit(url).path))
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
    k, link = keys(), args[0].split("#")[0]
    if link not in k:
        die("this computer has no delete key for that link, it expires by itself within 24 hours")
    rec = k[link] if isinstance(k[link], dict) else {"key": k[link], "ids": [link_id(link)]}
    for i in reversed(rec["ids"]):  # the list first, then its files
        call("DELETE", f"{BASE}/{i}", headers={"X-Delete-Key": rec["key"]}, missing_ok=True)
    del k[link]
    save_keys(k)
    print("deleted")


if __name__ == "__main__":
    cmd = {"send": send, "get": get, "delete": delete}.get(sys.argv[1] if len(sys.argv) > 1 else "")
    cmd(sys.argv[2:]) if cmd else print(__doc__.strip())
