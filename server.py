#!/usr/bin/env python3
"""READ DESK -- have your own models analyse a post, a page or a file, then review each other.

    python server.py            your models, from config.json (the page has a MODELS screen that writes it)
    python server.py --demo     two built-in pretend models, to look around without a model server

One process on 127.0.0.1. It serves one page and does the three things a browser page cannot:
  * talk to your model servers (any OpenAI-compatible /v1/chat/completions: llama.cpp, vLLM, SGLang, Ollama,
    LM Studio). They may be on localhost or your LAN: those addresses are yours, from your config.
  * read a public web page, or one post on X by its link, for you. Every such read goes through publicfetch,
    which refuses any address that is not public, at connect time, on every redirect.
  * fetch a post's picture (one host, pbs.twimg.com, and only real picture bytes).
  * search the web for a model that asked to look something up, IF you set a search source on the Models screen:
    your own SearXNG, or a Brave or Tavily API key. A model only ever names search words. This program runs at
    most LOOK_QUERIES searches and reads at most LOOK_PAGES pages for one answer, whatever the page asks for.

WHO MAY CALL IT. Only the page it served: every /api call must carry the token minted at start-up and written
into that page, and must name this server in its Host header. So another web page open in your browser cannot
use your models or read through this program (no token), and a hostile name that resolves to 127.0.0.1 cannot
either (wrong Host).

WHAT IT KEEPS. config.json beside this file: your model list, including any API key you typed. Nothing else.
Items and answers are kept by the page, in your browser.

Standard library only. Python 3.9 or later.
"""
import argparse
import html
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import publicfetch  # noqa: E402

FX = "https://api.fxtwitter.com/status/"        # a free third-party reader of single posts; tests point this elsewhere
BRAVE = "https://api.search.brave.com/res/v1/web/search"
TAVILY = "https://api.tavily.com/search"
PROVIDERS = ("searxng", "brave", "tavily")
LOOK_QUERIES, LOOK_PAGES, LOOK_PER_QUERY, LOOK_CHARS = 3, 4, 2, 6000
UA = "Mozilla/5.0 (X11; Linux x86_64) readdesk/0.1"
PAGE_BYTES, PAGE_CHARS, BODY_BYTES = 3 << 20, 120_000, 48 << 20
TOKEN = secrets.token_urlsafe(24)
DEMO = [{"id": "demo-a", "name": "Demo A", "base": "demo", "vision": True, "ctx": 32768},
        {"id": "demo-b", "name": "Demo B", "base": "demo", "vision": False, "ctx": 32768}]


# ---------------------------------------------------------------- the model list
class Config:
    def __init__(self, path, demo=False):
        self.path, self.demo, self.lock = path, demo, threading.Lock()
        self.search = {"provider": "demo", "url": "", "api_key": ""} if demo else {"provider": "", "url": "", "api_key": ""}
        self.models = [dict(m) for m in DEMO] if demo else self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                j = json.load(f)
            self.search = clean_search(j.get("search"), {})
            return [m for m in (clean_model(x, {}) for x in j.get("models", [])) if m]
        except (OSError, ValueError, AttributeError):
            return []

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"models": self.models, "search": self.search}, f, indent=1)
        os.replace(tmp, self.path)

    def public_search(self):
        with self.lock:
            return {"provider": self.search["provider"], "url": self.search["url"], "has_key": bool(self.search["api_key"])}

    def get_search(self):
        with self.lock:
            return dict(self.search)

    def set_search(self, row):
        if self.demo:
            raise ValueError("this is the demo: start without --demo to set your own search source")
        with self.lock:
            self.search = clean_search(row, self.search)
            self._save()

    def get(self, mid):
        with self.lock:
            return next((dict(m) for m in self.models if m["id"] == mid), None)

    def public(self):
        """The list as the page may see it: never a key, only whether there is one."""
        with self.lock:
            return [dict({k: v for k, v in m.items() if k != "api_key"}, has_key=bool(m.get("api_key"))) for m in self.models]

    def replace(self, rows):
        if self.demo:
            raise ValueError("this is the demo: start without --demo to add your own models")
        with self.lock:
            old = {m["id"]: m for m in self.models}
            new, seen = [], set()
            for r in rows if isinstance(rows, list) else []:
                m = clean_model(r, old)
                if m and m["id"] not in seen and len(new) < 24:
                    seen.add(m["id"])
                    new.append(m)
            self.models = new
            self._save()


def clean_model(r, old):
    """One row of the model list, checked. A row without an api_key keeps the key its id already had."""
    if not isinstance(r, dict):
        return None
    base = str(r.get("base") or "").strip().rstrip("/")
    base = re.sub(r"/v1$", "", base)
    u = urllib.parse.urlsplit(base)
    if u.scheme not in ("http", "https") or not u.hostname:
        return None
    name = " ".join(str(r.get("name") or "").split())[:40] or u.netloc
    mid = re.sub(r"[^a-z0-9]+", "-", str(r.get("id") or name).lower()).strip("-")[:40] or "model"
    key = r.get("api_key")
    key = str(key).strip()[:400] if isinstance(key, str) and key.strip() else (old.get(mid) or {}).get("api_key", "")
    try:
        ctx = max(2048, min(int(r.get("ctx") or 32768), 4_000_000))
    except (TypeError, ValueError):
        ctx = 32768
    extra = r.get("extra") if isinstance(r.get("extra"), dict) else {}
    return {"id": mid, "name": name, "base": base, "model": str(r.get("model") or "").strip()[:200], "api_key": key,
            "vision": bool(r.get("vision")), "ctx": ctx, "extra": extra}


def clean_search(r, old):
    """The search source, checked. No api_key in the row keeps the old one, if the provider is the same."""
    r = r if isinstance(r, dict) else {}
    prov = str(r.get("provider") or "").lower()
    if prov not in PROVIDERS:
        return {"provider": "", "url": "", "api_key": ""}
    url = re.sub(r"/search/?$", "", str(r.get("url") or "").strip().rstrip("/")) if prov == "searxng" else ""
    if prov == "searxng":
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("a SearXNG source needs its address, for example http://127.0.0.1:8888")
    key = r.get("api_key")
    key = str(key).strip()[:400] if isinstance(key, str) and key.strip() else (old.get("api_key", "") if old.get("provider") == prov else "")
    if prov in ("brave", "tavily") and not key:
        raise ValueError(f"a {prov.capitalize()} source needs its API key")
    return {"provider": prov, "url": url, "api_key": key if prov != "searxng" else ""}


# ---------------------------------------------------------------- talking to a model server
def upstream(m, path, body=None, timeout=1800):
    req = urllib.request.Request(m["base"] + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    if m.get("api_key"):
        req.add_header("Authorization", "Bearer " + m["api_key"])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))     # your own address: no proxy, no public-only rule
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read(BODY_BYTES).decode("utf-8", "replace"))


def probe(m):
    """Is the server up, and which model will be asked."""
    row = {"id": m["id"], "up": False, "serving": "", "choices": [], "why": ""}
    if m["base"] == "demo":
        return dict(row, up=True, serving="a pretend model")
    try:
        ids = [str(x.get("id")) for x in (upstream(m, "/v1/models", timeout=4).get("data") or []) if x.get("id")]
        row.update(up=bool(ids), choices=ids[:60], serving=m["model"] if m["model"] in ids else (ids[0] if ids else ""))
        if m["model"] and m["model"] not in ids and ids:
            row["why"] = f'"{m["model"]}" is not on this server; using {ids[0]}'
        if not ids:
            row["why"] = "the server lists no model"
    except Exception as e:                                                     # noqa: BLE001 -- shown to the user
        row["why"] = why(e)
    return row


def why(e):
    if isinstance(e, urllib.error.HTTPError):
        try:
            return f"HTTP {e.code} {e.read(400).decode('utf-8', 'replace')}"[:300]
        except Exception:                                                      # noqa: BLE001
            return f"HTTP {e.code}"
    return (getattr(e, "reason", None) and str(e.reason) or str(e) or type(e).__name__)[:300]


def demo_reply(m, messages):
    last = messages[-1]["content"]
    text = last if isinstance(last, str) else " ".join(p.get("text", "") for p in last)
    pics = 0 if isinstance(last, str) else sum(p.get("type") == "image_url" for p in last)
    time.sleep(1.2)
    if "Return ONLY JSON" in text:
        return '{"queries":["a pretend search", "a second pretend search"]}'
    if "wrote about" in text:
        return ("1. **RIGHT:** the reading of the main claim is fair.\n2. **WRONG OR UNSUPPORTED:** the figure is taken on trust.\n"
                f"3. **MISSED:** who benefits from the claim.\n\nPARTLY AGREE: sound on the claim, thin on the evidence. (a pretend answer from {m['name']})")
    return ("1. **CLAIM:** the item makes one main claim.\n2. **SUPPORT:** it gives little evidence for it.\n3. **GAPS:** no source is named.\n"
            f"4. **SO WHAT:** worth a second look before it is repeated.\n5. **VERDICT:** plausible, unverified. (a pretend answer from {m['name']}"
            + (f", which was shown {pics} picture{'s' if pics != 1 else ''}" if pics else "") + ")")


def chat(m, body):
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise ValueError("no messages")
    if m["base"] == "demo":
        return {"c": demo_reply(m, msgs), "fin": "stop", "tok": None, "model": "pretend"}
    serving = probe(m)["serving"] or m["model"]
    extra = dict(m.get("extra") or {})
    if body.get("effort") == "low" and isinstance(extra.get("chat_template_kwargs"), dict):
        # the page asks again at low effort after a reply that was all thinking; only for a model whose Thinking is set,
        # so a server that was never sent this field is not sent it now
        extra["chat_template_kwargs"] = dict({k: v for k, v in extra["chat_template_kwargs"].items() if k != "enable_thinking"}, reasoning_effort="low")
    sent = dict(extra, model=serving, messages=msgs, stream=False,
                max_tokens=max(1, min(int(body.get("max_tokens") or 4000), 64000)),
                temperature=max(0.0, min(float(body.get("temperature") or 0), 2.0)))
    d = upstream(m, "/v1/chat/completions", sent)
    ch = (d.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    thought = msg.get("reasoning_content") or msg.get("reasoning") or ""          # where a server puts thinking, when it separates it
    return {"c": msg.get("content") if isinstance(msg.get("content"), str) else "", "fin": str(ch.get("finish_reason") or ""),
            "thought": len(thought) if isinstance(thought, str) else 0,
            "thought_tail": " ".join(thought[-400:].split()) if isinstance(thought, str) else "",
            "tok": (d.get("usage") or {}).get("completion_tokens"), "model": serving}


# ---------------------------------------------------------------- reading the public web
class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "nav", "footer", "form"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "blockquote", "pre", "ul", "ol", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.title, self.in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self.in_title = False
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def lines(t):
    """Text with its line breaks kept: runs of spaces become one, three or more breaks become a blank line."""
    t = re.sub(r"[ \t\xa0]+", " ", str(t or "").replace("\r", ""))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" ?\n ?", "\n", t)).strip()


def html_text(raw):
    p = _Text()
    try:
        p.feed(raw)
    except Exception:                                                          # noqa: BLE001 -- a broken page still has text
        pass
    return " ".join(p.title.split())[:200], lines("".join(p.out))


def get_public(url, accept, cap, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    try:
        with publicfetch.open_public(req, timeout=timeout) as r:
            return r.geturl(), (r.headers.get_content_type() or ""), (r.headers.get_content_charset() or "utf-8"), r.read(cap + 1)
    except urllib.error.HTTPError as e:
        raise ValueError(f"the site answered HTTP {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        if publicfetch.refused(e):
            raise ValueError("this address, or one it redirects to, is not on the public web; this program reads the public web only") from None
        raise ValueError("could not connect: " + why(e)[:120]) from None


def read_page(url):
    final, ctype, charset, data = get_public(url, "text/html,text/plain;q=0.9,*/*;q=0.5", PAGE_BYTES)
    if ctype not in ("text/html", "application/xhtml+xml", "text/plain", "text/markdown"):
        raise ValueError(f"this link serves {ctype or 'something that is not text'}, which cannot be read here; save it and add it as a file")
    try:
        raw = data[:PAGE_BYTES].decode(charset, "replace")
    except LookupError:
        raw = data[:PAGE_BYTES].decode("utf-8", "replace")
    title, text = ("", lines(raw)) if ctype.startswith("text/") and ctype != "text/html" else html_text(raw)
    if len(text) < 200:
        raise ValueError("the page has almost no readable text (it may build itself with scripts, or ask for a login)")
    host = urllib.parse.urlsplit(final).hostname or ""
    return {"kind": "link", "url": final, "author": re.sub(r"^www\.", "", host), "title": title or text.split("\n")[0][:140],
            "text": text[:PAGE_CHARS], "cut": len(text) > PAGE_CHARS or len(data) > PAGE_BYTES, "media": []}


def _post(t):
    a = t.get("author") or {}
    media = []
    for mm in ((t.get("media") or {}).get("all") or [])[:6]:
        u = str(mm.get("url") or "")
        if u.startswith("https://"):
            media.append({"type": "photo" if mm.get("type") == "photo" else "video", "url": u})
    try:
        ts = int(t.get("created_timestamp") or 0)
    except (TypeError, ValueError):
        ts = 0
    sn = re.sub(r"\W", "", str(a.get("screen_name") or "unknown"))[:40] or "unknown"
    return {"author": sn, "name": " ".join(str(a.get("name") or "").split())[:60], "text": lines(t.get("text"))[:8000], "media": media, "ts": ts,
            "likes": int(t.get("likes") or 0), "reposts": int(t.get("retweets") or 0), "url": f"https://x.com/{sn}/status/{t.get('id')}"}


def read_x(status_id):
    _, _, _, data = get_public(FX + status_id, "application/json", 2 << 20)
    try:
        t = json.loads(data.decode("utf-8", "replace")).get("tweet") or {}
    except ValueError:
        t = {}
    if not t:
        raise ValueError("the post was not found (deleted, private, or the reader is down)")
    p = dict(_post(dict(t, id=t.get("id") or status_id)), kind="x")
    if isinstance(t.get("quote"), dict) and t["quote"].get("id"):
        p["quote"] = _post(t["quote"])
    if not p["text"] and not p["media"]:
        raise ValueError("the post came back empty")
    return p


def read_link(url):
    url = str(url or "").strip()
    if not re.match(r"https?://", url, re.I):
        url = "https://" + url
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or "." not in (u.hostname or "") or u.username or u.password:
        raise ValueError("that is not a web link")
    m = re.fullmatch(r"(?:www\.|mobile\.)?(?:x|twitter)\.com", (u.hostname or "").lower()) and re.search(r"/status(?:es)?/(\d{1,25})", u.path)
    return read_x(m.group(1)) if m else read_page(url)


# ---------------------------------------------------------------- a PDF from your own disk
PDF_PAGES = 400
PDF_HELP = ("reading a PDF needs one extra piece. Run:  python -m pip install pypdf   then start Read Desk again. "
            "(If pdftotext, from Poppler or Xpdf, is on your PATH, that is used instead.)")


def pdf_text(data):
    """(text, pages read, which reader). The core program needs nothing installed; a PDF needs pypdf (pure Python) or a
    pdftotext on the PATH. A PDF with no text layer (scanned pages) is refused with that reason: there is no OCR here."""
    if not data.startswith(b"%PDF"):
        raise ValueError("this is not a PDF file")
    try:
        import pypdf
    except ImportError:
        pypdf = None
    if pypdf is not None:
        try:
            rd = pypdf.PdfReader(io.BytesIO(data))
            if getattr(rd, "is_encrypted", False) and not rd.decrypt(""):
                raise ValueError("the PDF is locked with a password")
            pages = list(rd.pages)[:PDF_PAGES]
            text, how = "\n\n".join((p.extract_text() or "") for p in pages), "pypdf"
        except ValueError:
            raise
        except Exception as e:                                                 # noqa: BLE001 -- a broken file, in the library's words
            raise ValueError("the PDF could not be read: " + (str(e) or type(e).__name__)[:160]) from None
        n = len(pages)
    else:
        exe = shutil.which("pdftotext")
        if not exe:
            raise ValueError(PDF_HELP)
        fd, tmp = tempfile.mkstemp(suffix=".pdf")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            r = subprocess.run([exe, "-enc", "UTF-8", "-l", str(PDF_PAGES), tmp, "-"], capture_output=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ValueError("pdftotext could not read the PDF: " + (str(e) or type(e).__name__)[:160]) from None
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        if r.returncode != 0:
            raise ValueError("pdftotext could not read the PDF: " + r.stderr.decode("utf-8", "replace").strip()[:160])
        raw = r.stdout.decode("utf-8", "replace")
        n, text, how = raw.count("\f") or 1, raw.replace("\f", "\n\n"), "pdftotext"
    text = lines(text)
    if len(text) < 20:
        raise ValueError("the PDF has no text in it (scanned pages, most likely); this program does not read pictures of text")
    return text, n, how


# ---------------------------------------------------------------- searching the web, for a model that asked
def _api_json(req, what):
    try:
        with publicfetch.open_public(req, timeout=25) as r:
            return json.loads(r.read(4 << 20).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise ValueError({401: f"{what} refused the API key", 403: f"{what} refused the API key", 422: f"{what} refused the API key or the request",
                          429: f"{what} says the rate or quota limit is reached", 432: f"{what} says the plan limit is reached",
                          433: f"{what} says the pay-as-you-go limit is reached"}.get(e.code, f"{what} answered HTTP {e.code}")) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ValueError(f"could not reach {what}: {why(e)[:120]}") from None


def web_search(s, query, k=5):
    """Rows of title, url, snippet from the configured source. ValueError says why there are none."""
    query = " ".join(str(query or "").split())[:300]
    prov = s.get("provider")
    if not query:
        return []
    if prov == "demo":
        return [{"title": f"A pretend result for {query}", "url": "https://example.org/pretend", "snippet": "The demo does not search the web."}]
    if prov == "brave":
        req = urllib.request.Request(BRAVE + "?" + urllib.parse.urlencode({"q": query, "count": k, "text_decorations": "false"}),
                                     headers={"X-Subscription-Token": s["api_key"], "Accept": "application/json", "User-Agent": UA})
        rows = [(r.get("title"), r.get("url"), r.get("description")) for r in ((_api_json(req, "Brave").get("web") or {}).get("results") or [])]
    elif prov == "tavily":
        req = urllib.request.Request(TAVILY, data=json.dumps({"query": query, "max_results": k, "search_depth": "basic"}).encode(),
                                     headers={"Authorization": "Bearer " + s["api_key"], "Content-Type": "application/json", "User-Agent": UA})
        rows = [(r.get("title"), r.get("url"), r.get("content")) for r in (_api_json(req, "Tavily").get("results") or [])]
    elif prov == "searxng":
        req = urllib.request.Request(s["url"] + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"}), headers={"User-Agent": UA})
        try:                                                                   # your own SearXNG, at your address: no public-only rule
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=25) as r:
                j = json.loads(r.read(4 << 20).decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise ValueError(f"SearXNG answered HTTP {e.code}" + (" (its JSON output must be enabled: search.formats in settings.yml)" if e.code == 403 else "")) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise ValueError("could not reach SearXNG: " + why(e)[:120]) from None
        rows = [(r.get("title"), r.get("url"), r.get("content")) for r in (j.get("results") or [])]
    else:
        raise ValueError("no search source is set: add one on the Models screen")
    out = []
    for t, u, c in rows:
        if isinstance(u, str) and re.match(r"https?://", u, re.I):
            out.append({"title": " ".join(html.unescape(re.sub(r"<[^>]+>", "", str(t or u))).split())[:160],
                        "url": u, "snippet": " ".join(html.unescape(re.sub(r"<[^>]+>", "", str(c or ""))).split())[:300]})
    return out[:k]


def lookup(s, queries, skip=()):
    """What one answer may look up: at most LOOK_QUERIES searches, LOOK_PAGES pages, LOOK_PER_QUERY pages a search.
    The caps are here, not in the page. Links to X are left out (a post is read by its link, not as a page)."""
    qs = []
    for q in queries if isinstance(queries, list) else []:
        q = " ".join(str(q).split())[:120] if isinstance(q, str) else ""
        if q and q not in qs:
            qs.append(q)
    qs, found, seen, notes = qs[:LOOK_QUERIES], [], {str(u) for u in skip}, []
    for q in qs:
        try:
            rows = web_search(s, q)
        except ValueError as e:
            notes.append(str(e))
            break                                                              # a refused key or a dead source will not recover on the next query
        took = 0
        for r in rows:
            if len(found) >= LOOK_PAGES or took >= LOOK_PER_QUERY:
                break
            if r["url"] in seen or re.match(r"https?://(www\.)?(x|twitter)\.com/", r["url"], re.I):
                continue
            seen.add(r["url"])
            took += 1
            text = ""
            if s.get("provider") != "demo":
                try:
                    text = read_page(r["url"])["text"][:LOOK_CHARS]
                except ValueError:
                    text = ""
            found.append({"id": "W" + str(len(found) + 1), "title": r["title"], "url": r["url"], "q": q, "snippet": r["snippet"], "text": text, "read": bool(text)})
    return {"queries": qs, "sources": found, "notes": notes}


# ---------------------------------------------------------------- the server
class Handler(BaseHTTPRequestHandler):
    server_version = "readdesk/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, obj, ctype="application/json"):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def allowed(self, q=None):
        """This server by name, and the page's token. An Origin, when sent, must be this server too."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if (self.headers.get("Host") or "").lower() not in hosts:
            return False
        origin = self.headers.get("Origin")
        if origin and origin.lower() not in {"http://" + x for x in hosts}:
            return False
        if q is None:
            return True
        tok = self.headers.get("X-Desk-Token") or (q.get("t") or [""])[0]
        return secrets.compare_digest(tok.encode(), TOKEN.encode())

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            if not self.allowed():
                return self.send(403, {"error": "open this program at the address it printed"})
            with open(os.path.join(HERE, "index.html"), encoding="utf-8") as f:
                page = f.read().replace("__TOKEN__", TOKEN).replace("__DEMO__", "1" if self.server.cfg.demo else "")
            self.send_response(200)
            data = page.encode()
            for k, v in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
                         ("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                                     "img-src 'self' data: blob:; connect-src 'self'; base-uri 'none'; form-action 'none'")):
                self.send_header(k, v)
            self.end_headers()
            return self.wfile.write(data)
        if not self.allowed(q):
            return self.send(403, {"error": "not from this program's own page"})
        if u.path == "/api/models":
            ms = self.server.cfg.public()
            rows = [None] * len(ms)

            def one(i, m):
                rows[i] = dict(m, **probe(self.server.cfg.get(m["id"]) or m))
            ts = [threading.Thread(target=one, args=(i, m)) for i, m in enumerate(ms)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            return self.send(200, {"models": rows, "demo": self.server.cfg.demo, "search": self.server.cfg.public_search()})
        if u.path == "/api/image":
            try:
                kind, data = publicfetch.read_image((q.get("u") or [""])[0])
            except ValueError as e:
                return self.send(404, {"error": str(e)})
            return self.send(200, data, kind)
        self.send(404, {"error": "no such address"})

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path)
        if not self.allowed({}):
            return self.send(403, {"error": "not from this program's own page"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > BODY_BYTES:
                return self.send(413, {"error": "too large"})
            if u.path == "/api/pdf":                                           # the file's own bytes, not JSON
                text, pages, how = pdf_text(self.rfile.read(n))
                return self.send(200, {"text": text[:PAGE_CHARS], "cut": len(text) > PAGE_CHARS, "pages": pages, "reader": how})
            body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            if not isinstance(body, dict):
                raise ValueError("the body must be an object")
            if u.path == "/api/read":
                return self.send(200, read_link(body.get("url")))
            if u.path == "/api/models":
                self.server.cfg.replace(body.get("models"))
                return self.send(200, {"ok": True})
            if u.path == "/api/search-config":
                self.server.cfg.set_search(body.get("search"))
                return self.send(200, {"ok": True})
            if u.path == "/api/search-test":                                   # one real search with what is saved
                return self.send(200, {"results": web_search(self.server.cfg.get_search(), body.get("query") or "weather", 3)})
            if u.path == "/api/lookup":
                s = self.server.cfg.get_search()
                if not s["provider"]:
                    raise ValueError("no search source is set: add one on the Models screen")
                return self.send(200, lookup(s, body.get("queries"), body.get("skip") if isinstance(body.get("skip"), list) else ()))
            if u.path == "/api/chat":
                m = self.server.cfg.get(str(body.get("model") or ""))
                if not m:
                    return self.send(404, {"error": "no such model in your list"})
                try:
                    return self.send(200, chat(m, body))
                except ValueError:
                    raise
                except Exception as e:                                         # noqa: BLE001 -- the model server's own words
                    return self.send(502, {"error": "the model server: " + why(e)})
        except ValueError as e:
            return self.send(400, {"error": str(e)[:300]})
        self.send(404, {"error": "no such address"})


def make(port=8787, config=None, demo=False):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    srv.cfg = Config(config or os.path.join(HERE, "config.json"), demo)
    return srv


def main():
    ap = argparse.ArgumentParser(description="Have your own models analyse a post, a page or a file, then review each other.")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--config", help="where the model list is kept (default: config.json beside this file)")
    ap.add_argument("--demo", action="store_true", help="two pretend models, no model server needed")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    try:
        srv = make(a.port, a.config, a.demo)
    except OSError:
        sys.exit(f"Port {a.port} is already in use: another Read Desk may be running (close it, or its terminal), "
                 f"or start this one on another port:  python server.py --port {a.port + 1}")
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"READ DESK is at {url}   (Ctrl+C stops it)" + ("   [demo: pretend models]" if a.demo else ""))
    if not a.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
