# Read Desk

Have your own models analyse a post, a web page or a file, each on its own, then have them review each other's answers.

One Python file and one page. Nothing leaves your machine except the page you ask it to read and the calls to your own models.

## Run it

Python 3.9 or later. Nothing to install.

    python server.py --demo     # two pretend models, to look around
    python server.py            # your own models

It opens `http://127.0.0.1:8787/`. Press **Models** and add each model server by its address
(llama.cpp, vLLM, SGLang, Ollama, LM Studio: anything with an OpenAI-style `/v1/chat/completions`).

## What it does

- **Add a link.** Any public page is read as text. A link to a post on X is read with its pictures and the post it
  quotes, through `api.fxtwitter.com`, a free third-party reader (that service sees which post you asked for).
- **Add a file.** Text files, PDFs and pictures, by the button or by dropping them on the page. A PDF needs one
  extra piece: `python -m pip install pypdf` (or a `pdftotext` on your PATH). A scanned PDF with no text layer
  cannot be read.
- **Analyse.** Tick models; each gets the item alone. Type the task in your own words, or leave it empty for the
  standard analysis. A model marked as seeing gets the pictures.
- **Review.** A finished answer can be handed to the other ticked models; a review can be reviewed in turn.

## Letting models look things up (optional)

Press **Models**, and under *Web search* choose a source:

| Source | What you give it |
|---|---|
| SearXNG | the address of your own instance; its JSON output must be enabled (`search.formats` in its `settings.yml`) |
| Brave Search API | an API key |
| Tavily API | an API key |

**Save and test** runs one search and shows the first result. A **Look things up** switch then appears beside the
models. With it on, before a model answers it names up to 3 searches; the program runs them, reads up to 4 of the
pages found (6,000 characters of each) and gives them to the model as labelled sources, which the answer lists.

- A model only names search words. It never supplies an address and never fetches anything.
- The limits (3 searches, 4 pages an answer) are counted by the program, not by the page.
- Each answer with the switch on costs up to 3 searches at your provider. An analysis by four models is up to 12.
- Your search words go to the source you chose, and the pages found are fetched from this machine.

## Models that think

A model that thinks before it answers can spend its whole allowance (6,000 tokens an answer) thinking; the page then
says so. Set **Thinking** for that model on the Models screen (off, low, medium, high); medium is a good start.
It is sent as `chat_template_kwargs`, which vLLM, SGLang and llama.cpp hand to the model's template. Leave it at
"as the server sets it" for a server that refuses fields it does not know. Anything else a server needs can go in
that model's row in `config.json`, under `extra`, which is sent with every request:

    "extra": {"chat_template_kwargs": {"reasoning_effort": "medium"}}

## What it does not do yet

- Search X.
- Read Office files or scanned PDFs, or show a video to a model.
- Stream answers: an answer appears when it is finished.

## What it keeps, and where

| What | Where |
|---|---|
| Your model list and search source, including any API key you typed | `config.json` beside `server.py`, in plain text |
| Items and answers | this browser's local storage |

Nothing else is stored, and nothing is sent anywhere except: the page you asked to read, the post reader above, the
picture host `pbs.twimg.com`, your own model servers, and, if you set one, your search source and the pages it finds.

## The limits it sets itself

- It listens on `127.0.0.1` only. Every call to it must carry a token minted at start-up and written into the page,
  and must address it by its own name, so another web page in your browser cannot use it.
- Links are read through `publicfetch.py`, which refuses any address that is not public, checked at connect time on
  every redirect. A link cannot be used to reach your router, a NAS or a cloud metadata address.
- A picture is fetched from one host, at most 6 MB, and must be a real JPEG, PNG, GIF or WebP by its own bytes.
- Everything a post, page or picture says is handed to a model marked as data. That is a request to the model, not a
  guarantee: a page can still try to steer one. Nothing a model writes is acted on; it is only shown.

## Tests

    python -m unittest test_server -v

Eighteen tests, no internet needed. The page itself is not covered by tests: it was checked by hand in Chromium.

Tried against real servers on 2026-12-03: SGLang, vLLM, a llama.cpp-based server and Ollama, each shown a picture.
Run on Python 3.9.13, 3.12 and 3.13. Looking things up was run for real through SearXNG; the Brave and Tavily paths
follow their API documentation and are tested against a pretend service only, not with a real key.
PDF reading was run for real with pypdf 7.2.0 and with pdftotext, on small PDFs made for the test.
Not tried: LM Studio, hosted APIs, Firefox, Safari, large or unusual PDFs.

## Licence

MIT. See `LICENSE`.
