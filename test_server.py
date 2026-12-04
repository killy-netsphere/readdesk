"""Tests for the local server. Standard library only:  python -m unittest test_server -v   (from this folder)

No internet: a pretend model server and a pretend website run on loopback. For the website the tests name 127.0.0.1
"public" by replacing publicfetch._is_public; the first test class leaves it alone and checks that loopback is refused."""
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import publicfetch as pf
import server as S

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64
LONG = "<html><head><title>A  Title</title><style>p{}</style></head><body><nav>menu</nav><script>evil()</script>" \
       "<h1>Heading</h1><p>First   paragraph of the page, long enough to count as readable text for the reader.</p>" \
       "<p>Second paragraph.<br>Same paragraph, next line. " + "More words here. " * 12 + "</p></body></html>"
POST = {"tweet": {"id": "42", "text": "Line one\n\nLine two", "likes": 7, "retweets": 2, "created_timestamp": 1796000000,
                  "author": {"name": "A Person", "screen_name": "person"},
                  "media": {"all": [{"type": "photo", "url": "https://pbs.twimg.com/media/a.jpg"}, {"type": "video", "url": "https://video.twimg.com/v.mp4"},
                                    {"type": "photo", "url": "http://insecure.example/x.jpg"}]},
                  "quote": {"id": "41", "text": "the quoted post", "likes": 400, "retweets": 9, "author": {"name": "Q", "screen_name": "quoted"},
                            "media": {"all": [{"type": "photo", "url": "https://pbs.twimg.com/media/q.jpg"}]}}}}


class Quick(ThreadingHTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


def serve(handler):
    s = Quick(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, "http://127.0.0.1:%d" % s.server_address[1]


class Upstream(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/v1/models":
            return self._send(200, {"data": [{"id": "model-one"}, {"id": "model-two"}]})
        base = "http://127.0.0.1:%d" % self.server.server_address[1]
        if self.path.startswith("/brave?"):
            Upstream.seen.append(("brave", self.path))
            if self.headers.get("X-Subscription-Token") != "bk":
                return self._send(422, {"error": {"code": "SUBSCRIPTION_TOKEN_INVALID"}})
            return self._send(200, {"web": {"results": [{"title": "A <strong>Brave</strong> hit", "url": base + "/page", "description": "about <strong>it</strong> &amp; more"},
                                                        {"title": "no url"}, {"title": "bad", "url": "javascript:alert(1)"}]}})
        if self.path.startswith("/search?"):
            Upstream.seen.append(("searx", self.path))
            return self._send(200, {"results": [{"title": "On X", "url": "https://x.com/a/status/1", "content": "a post"}, {"title": "The page", "url": base + "/page", "content": "snip"},
                                                {"title": "Thin", "url": base + "/thin", "content": "thin snip"}, {"title": "Third", "url": base + "/page?3", "content": "third"}]})
        if self.path.split("?")[0] == "/page":
            b = LONG.encode()
        elif self.path == "/thin":
            b = b"<html><body><p>hi</p></body></html>"
        elif self.path == "/status/42":
            return self._send(200, POST)
        elif self.path == "/status/404":
            return self._send(200, {"code": 404})
        elif self.path == "/pdf":
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", "4")
            self.end_headers()
            return self.wfile.write(b"%PDF")
        else:
            return self._send(404, {})
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tavily":
            Upstream.seen.append(("tavily", body))
            if self.headers.get("Authorization") != "Bearer tk":
                return self._send(401, {"detail": "Unauthorized"})
            return self._send(200, {"results": [{"title": "A Tavily hit", "url": "http://127.0.0.1:%d/page" % self.server.server_address[1], "content": "tavily says"}]})
        Upstream.seen.append((self.headers.get("Authorization"), body))
        if body["messages"][-1]["content"] == "think":
            return self._send(200, {"choices": [{"message": {"content": "", "reasoning": "hmm " * 50}, "finish_reason": "length"}], "usage": {"completion_tokens": 300}})
        if body["messages"][-1]["content"] == "boom":
            return self._send(400, {"error": "Model only supports text input"})
        self._send(200, {"choices": [{"message": {"content": "<think>x</think>an answer"}, "finish_reason": "stop"}], "usage": {"completion_tokens": 5}})


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up, cls.upurl = serve(Upstream)
        cls.cfgpath = os.path.join(tempfile.mkdtemp(prefix="readdesk-test-"), "config.json")
        cls.srv = S.make(0, cls.cfgpath)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_address[1]
        cls.base = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        for s in (cls.srv, cls.up):
            s.shutdown()
            s.server_close()

    def call(self, path, body=None, token=S.TOKEN, headers=None, raw=False):
        h = dict(headers or {})
        if token:
            h["X-Desk-Token"] = token
        if body is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=20) as r:
                data = r.read()
                return r.status, (data if raw else json.loads(data)), r.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), e.headers


class WhoMayCall(Base):
    def test_token_and_host(self):
        self.assertEqual(self.call("/api/models", token="")[0], 403)
        self.assertEqual(self.call("/api/models", token="wrong")[0], 403)
        self.assertEqual(self.call("/api/read", {"url": "https://example.org"}, token="")[0], 403)
        self.assertEqual(self.call("/api/models", headers={"Host": "evil.example:%d" % self.port})[0], 403)      # a name rebound to 127.0.0.1
        self.assertEqual(self.call("/api/models", headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("/", token="", headers={"Host": "evil.example"}, raw=False)[0], 403)
        self.assertEqual(self.call("/api/models")[0], 200)
        self.assertEqual(self.call("/api/models", headers={"Origin": self.base})[0], 200)

    def test_page_carries_the_token_and_a_policy(self):
        code, page, hd = self.call("/", token="", raw=True)
        self.assertEqual(code, 200)
        self.assertIn(S.TOKEN.encode(), page)
        self.assertNotIn(b"__TOKEN__", page)
        self.assertIn("connect-src 'self'", hd["Content-Security-Policy"])

    def test_loopback_and_lan_are_not_read(self):
        for u in (self.upurl + "/page", "http://10.0.0.1/", "http://169.254.169.254/latest", "http://localhost/x", "file:///etc/passwd", "http://user:pw@example.org/"):
            code, j, _ = self.call("/api/read", {"url": u})
            self.assertEqual(code, 400, u)
            self.assertRegex(j["error"], "public web|not a web link", u)
        self.assertEqual(self.call("/api/image?u=" + urllib.request.quote(self.upurl + "/x.png", safe=""))[0], 404)
        self.assertEqual(self.call("/api/image?u=https%3A%2F%2Fevil.example%2Fa.png")[0], 404)


class Reading(Base):
    def setUp(self):
        self.addCleanup(setattr, pf, "_is_public", pf.is_public_ip)
        self.addCleanup(setattr, S, "FX", S.FX)
        pf._is_public = lambda ip: str(ip) == "127.0.0.1"
        S.FX = self.upurl + "/status/"

    def test_a_page_becomes_text(self):
        code, j, _ = self.call("/api/read", {"url": self.upurl + "/page"})
        self.assertEqual(code, 200, j)
        self.assertEqual((j["kind"], j["title"], j["author"]), ("link", "A Title", "127.0.0.1"))
        self.assertTrue(j["text"].startswith("Heading\n\nFirst paragraph of the page"))
        self.assertIn("Second paragraph.\nSame paragraph, next line.", j["text"])
        for gone in ("evil()", "menu", "p{}"):
            self.assertNotIn(gone, j["text"])

    def test_what_cannot_be_read_says_why(self):
        self.assertIn("almost no readable text", self.call("/api/read", {"url": self.upurl + "/thin"})[1]["error"])
        self.assertIn("application/pdf", self.call("/api/read", {"url": self.upurl + "/pdf"})[1]["error"])
        self.assertIn("HTTP 404", self.call("/api/read", {"url": self.upurl + "/nope"})[1]["error"])

    def test_a_post_by_its_link(self):
        code, j, _ = self.call("/api/read", {"url": "https://twitter.com/person/status/42?s=20"})
        self.assertEqual(code, 200, j)
        self.assertEqual((j["kind"], j["author"], j["text"], j["likes"], j["reposts"], j["url"]), ("x", "person", "Line one\n\nLine two", 7, 2, "https://x.com/person/status/42"))
        self.assertEqual(j["media"], [{"type": "photo", "url": "https://pbs.twimg.com/media/a.jpg"}, {"type": "video", "url": "https://video.twimg.com/v.mp4"}])
        self.assertEqual((j["quote"]["author"], j["quote"]["text"], len(j["quote"]["media"])), ("quoted", "the quoted post", 1))
        self.assertIn("not found", self.call("/api/read", {"url": "x.com/a/status/404"})[1]["error"])


class Models(Base):
    def test_save_probe_chat_and_the_key_never_comes_back(self):
        rows = [{"name": "My Model", "base": self.upurl + "/v1/", "api_key": "sk-secret", "vision": True, "ctx": 65536, "extra": {"chat_template_kwargs": {"reasoning_effort": "medium"}}},
                {"name": "Dead", "base": "http://127.0.0.1:9"}, {"name": "junk", "base": "ftp://x"}, "not a row"]
        self.assertEqual(self.call("/api/models", {"models": rows})[0], 200)
        code, j, _ = self.call("/api/models")
        ms = j["models"]
        self.assertEqual([(m["id"], m["up"]) for m in ms], [("my-model", True), ("dead", False)])
        self.assertEqual((ms[0]["serving"], ms[0]["has_key"], ms[0]["base"], ms[0]["vision"], ms[0]["ctx"]), ("model-one", True, self.upurl, True, 65536))
        self.assertNotIn("sk-secret", json.dumps(j))
        self.assertTrue(ms[1]["why"])
        with open(self.cfgpath, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["models"][0]["api_key"], "sk-secret")
        # a save without the key keeps it; a chosen model that exists is used
        self.call("/api/models", {"models": [{"id": "my-model", "name": "My Model", "base": self.upurl, "model": "model-two", "extra": rows[0]["extra"]}]})
        Upstream.seen.clear()
        code, r, _ = self.call("/api/chat", {"model": "my-model", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50, "temperature": 0.3})
        self.assertEqual((code, r["c"], r["fin"], r["tok"], r["model"], r["thought"]), (200, "<think>x</think>an answer", "stop", 5, "model-two", 0))
        auth, sent = Upstream.seen[0]
        self.assertEqual(auth, "Bearer sk-secret")
        self.assertEqual((sent["model"], sent["max_tokens"], sent["stream"], sent["chat_template_kwargs"]), ("model-two", 50, False, {"reasoning_effort": "medium"}))
        r = self.call("/api/chat", {"model": "my-model", "messages": [{"role": "user", "content": "think"}]})[1]
        self.assertEqual((r["c"], r["fin"], r["thought"], r["tok"]), ("", "length", 200, 300))          # all thinking, no answer: the page can say so
        self.assertTrue(r["thought_tail"].endswith("hmm hmm"))
        Upstream.seen.clear()                                                   # asked again at low effort: only the effort changes
        self.call("/api/chat", {"model": "my-model", "messages": [{"role": "user", "content": "hi"}], "effort": "low"})
        self.assertEqual(Upstream.seen[0][1]["chat_template_kwargs"], {"reasoning_effort": "low"})
        self.assertNotIn("effort", Upstream.seen[0][1])
        # the model server's refusal reaches the page in its own words; an unknown model is a 404
        code, r, _ = self.call("/api/chat", {"model": "my-model", "messages": [{"role": "user", "content": "boom"}]})
        self.assertEqual(code, 502)
        self.assertIn("only supports text input", r["error"])
        self.assertEqual(self.call("/api/chat", {"model": "nope", "messages": [{"role": "user", "content": "x"}]})[0], 404)
        self.assertEqual(self.call("/api/chat", {"model": "my-model", "messages": []})[0], 400)


class Searching(Base):
    def setUp(self):
        for name in ("BRAVE", "TAVILY"):
            self.addCleanup(setattr, S, name, getattr(S, name))
        self.addCleanup(setattr, pf, "_is_public", pf.is_public_ip)
        pf._is_public = lambda ip: str(ip) == "127.0.0.1"
        S.BRAVE, S.TAVILY = self.upurl + "/brave", self.upurl + "/tavily"
        Upstream.seen.clear()

    def set(self, **row):
        return self.call("/api/search-config", {"search": row})

    def test_nothing_is_searched_until_a_source_is_set(self):
        self.set(provider="")
        self.assertEqual(self.call("/api/models")[1]["search"], {"provider": "", "url": "", "has_key": False})
        code, j, _ = self.call("/api/lookup", {"queries": ["x"]})
        self.assertEqual(code, 400)
        self.assertIn("no search source", j["error"])
        self.assertEqual(self.set(provider="brave")[0], 400)                    # a key provider without a key
        self.assertEqual(self.set(provider="searxng", url="ftp://x")[0], 400)
        self.assertEqual(Upstream.seen, [])

    def test_brave(self):
        self.assertEqual(self.set(provider="brave", api_key="bk")[0], 200)
        pub = self.call("/api/models")[1]["search"]
        self.assertEqual(pub, {"provider": "brave", "url": "", "has_key": True})
        r = self.call("/api/search-test", {"query": "local  models"})[1]["results"]
        self.assertEqual(r, [{"title": "A Brave hit", "url": self.upurl + "/page", "snippet": "about it & more"}])     # tags and entities cleaned; rows without a web link dropped
        self.assertIn("q=local+models", Upstream.seen[0][1])
        self.assertIn("text_decorations=false", Upstream.seen[0][1])
        self.set(provider="brave")                                              # saved again without the key: it is kept
        self.assertEqual(len(self.call("/api/search-test", {"query": "x"})[1]["results"]), 1)
        self.set(provider="brave", api_key="wrong")
        self.assertIn("Brave refused the API key", self.call("/api/search-test", {"query": "x"})[1]["error"])
        with open(self.cfgpath, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["search"]["api_key"], "wrong")       # on disk only, never in an answer to the page

    def test_tavily(self):
        self.set(provider="tavily", api_key="tk")
        r = self.call("/api/search-test", {"query": "q"})[1]["results"]
        self.assertEqual(r[0]["snippet"], "tavily says")
        self.assertEqual(Upstream.seen[0][1], {"query": "q", "max_results": 3, "search_depth": "basic"})
        self.set(provider="tavily", api_key="nope")
        self.assertIn("Tavily refused the API key", self.call("/api/search-test", {"query": "q"})[1]["error"])
        self.set(provider="searxng", url=self.upurl)                           # another provider does not inherit the key
        with open(self.cfgpath, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["search"], {"provider": "searxng", "url": self.upurl, "api_key": ""})

    def test_lookup_is_capped_here_and_reads_the_pages(self):
        self.set(provider="searxng", url=self.upurl + "/search")
        code, j, _ = self.call("/api/lookup", {"queries": ["one", " one ", "two", "three", "four", 5, ""], "skip": [self.upurl + "/page?3"]})
        self.assertEqual(code, 200, j)
        self.assertEqual(j["queries"], ["one", "two", "three"])                 # three at most, duplicates and non-text dropped
        self.assertEqual(len([x for x in Upstream.seen if x[0] == "searx"]), 3)
        src = j["sources"]
        self.assertEqual([(s_["id"], s_["title"], s_["read"], s_["q"]) for s_ in src], [("W1", "The page", True, "one"), ("W2", "Thin", False, "one")])
        self.assertTrue(src[0]["text"].startswith("Heading"))                   # the page's text; the X link and the skipped page were never read
        self.assertEqual((src[1]["text"], src[1]["snippet"]), ("", "thin snip"))
        self.assertLessEqual(len(src), S.LOOK_PAGES)

    def test_a_dead_source_stops_the_lookup_and_says_why(self):
        self.set(provider="searxng", url="http://127.0.0.1:9")
        j = self.call("/api/lookup", {"queries": ["a", "b"]})[1]
        self.assertEqual(j["sources"], [])
        self.assertEqual(len(j["notes"]), 1)
        self.assertIn("could not reach SearXNG", j["notes"][0])


def tiny_pdf(text):
    """A one-page PDF with one line of text, built by hand so the test needs no PDF writer."""
    stream = ("BT /F1 18 Tf 40 700 Td (" + text + ") Tj ET").encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs):
        offs.append(len(out))
        out += str(i + 1).encode() + b" 0 obj\n" + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(("%010d 00000 n \n" % o).encode() for o in offs)
    return out + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n"


class Pdf(Base):
    def post(self, data):
        req = urllib.request.Request(self.base + "/api/pdf", data=data, headers={"X-Desk-Token": S.TOKEN, "Content-Type": "application/pdf"})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def setUp(self):
        self.addCleanup(sys.modules.pop, "pypdf", None) if "pypdf" not in sys.modules else self.addCleanup(sys.modules.__setitem__, "pypdf", sys.modules["pypdf"])
        self.addCleanup(setattr, S.shutil, "which", S.shutil.which)

    def test_with_neither_reader_it_says_what_to_install(self):
        sys.modules["pypdf"] = None                                             # makes "import pypdf" fail
        S.shutil.which = lambda name: None
        code, j = self.post(tiny_pdf("Hello from a PDF file, enough text to count."))
        self.assertEqual(code, 400)
        self.assertIn("pip install pypdf", j["error"])
        self.assertEqual(self.post(b"not a pdf at all")[0], 400)

    def test_with_pypdf(self):
        class Page:
            def __init__(self, t):
                self.t = t

            def extract_text(self):
                return self.t

        class Reader:
            is_encrypted = False

            def __init__(self, f):
                assert f.read(4) == b"%PDF"
                self.pages = [Page("Page one,  first line.\nSecond line."), Page(None), Page("Page three.")]
        fake = type(sys)("pypdf")
        fake.PdfReader = Reader
        sys.modules["pypdf"] = fake
        code, j = self.post(tiny_pdf("ignored by the stand-in reader"))
        self.assertEqual((code, j["text"], j["pages"], j["reader"], j["cut"]), (200, "Page one, first line.\nSecond line.\n\nPage three.", 3, "pypdf", False))
        Reader.is_encrypted, Reader.decrypt = True, lambda self, pw: 0
        self.assertIn("locked with a password", self.post(tiny_pdf("x"))[1]["error"])
        Reader.is_encrypted, fake.PdfReader = False, type("Empty", (), {"is_encrypted": False, "__init__": lambda self, f: setattr(self, "pages", [Page("")])})
        self.assertIn("no text in it", self.post(tiny_pdf("x"))[1]["error"])

    @unittest.skipUnless(shutil.which("pdftotext"), "no pdftotext on this machine")
    def test_with_a_real_pdftotext(self):
        sys.modules["pypdf"] = None
        code, j = self.post(tiny_pdf("Hello from a PDF file, enough text to count."))
        self.assertEqual((code, j.get("text"), j.get("pages"), j.get("reader")), (200, "Hello from a PDF file, enough text to count.", 1, "pdftotext"), j)

    def test_the_token_is_needed(self):
        req = urllib.request.Request(self.base + "/api/pdf", data=tiny_pdf("x"), headers={"Content-Type": "application/pdf"})
        with self.assertRaises(urllib.error.HTTPError) as c:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=20)
        self.assertEqual(c.exception.code, 403)


class Demo(unittest.TestCase):
    def test_demo_answers_without_a_model_server_and_its_list_is_fixed(self):
        cfg = S.Config(os.path.join(tempfile.mkdtemp(prefix="readdesk-test-"), "c.json"), demo=True)
        self.assertEqual([m["id"] for m in cfg.public()], ["demo-a", "demo-b"])
        self.assertTrue(S.probe(cfg.get("demo-a"))["up"])
        r = S.chat(cfg.get("demo-a"), {"messages": [{"role": "user", "content": [{"type": "text", "text": "Analyse"}, {"type": "image_url", "image_url": {"url": "data:"}}]}]})
        self.assertIn("shown 1 picture", r["c"])
        self.assertIn("queries", S.chat(cfg.get("demo-b"), {"messages": [{"role": "user", "content": "x Return ONLY JSON y"}]})["c"])
        look = S.lookup(cfg.get_search(), ["a", "b"])
        self.assertEqual((len(look["sources"]), look["sources"][0]["read"]), (1, False))   # pretend results, nothing fetched
        with self.assertRaises(ValueError):
            cfg.set_search({"provider": "brave", "api_key": "k"})
        with self.assertRaises(ValueError):
            cfg.replace([])
        self.assertFalse(os.path.exists(cfg.path))


class Parts(unittest.TestCase):
    def test_lines_and_rows(self):
        self.assertEqual(S.lines("a  b \n\n\n\n c\r\n d "), "a b\n\nc\nd")
        self.assertIsNone(S.clean_model({"base": "javascript:alert(1)"}, {}))
        m = S.clean_model({"base": "http://h:1/v1", "ctx": "x"}, {})
        self.assertEqual((m["id"], m["name"], m["base"], m["ctx"], m["api_key"]), ("h-1", "h:1", "http://h:1", 32768, ""))


if __name__ == "__main__":
    unittest.main()
