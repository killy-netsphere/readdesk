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
- **Add a file.** Text files and pictures, by the button or by dropping them on the page.
- **Analyse.** Tick models; each gets the item alone. Type the task in your own words, or leave it empty for the
  standard analysis. A model marked as seeing gets the pictures.
- **Review.** A finished answer can be handed to the other ticked models; a review can be reviewed in turn.

## Models that think

A model that thinks before it answers can spend its whole allowance (6,000 tokens an answer) thinking; the page then
says so. To lower a model's thinking effort, add what its server takes to that model's row in `config.json`, under
`extra`: it is sent with every request. For example, for a Qwen model on vLLM or SGLang:

    "extra": {"chat_template_kwargs": {"reasoning_effort": "medium"}}

## What it does not do yet

- Search X, or look things up on the web for a model.
- Read PDF or Office files, or show a video to a model.
- Stream answers: an answer appears when it is finished.

## What it keeps, and where

| What | Where |
|---|---|
| Your model list, including any API key you typed | `config.json` beside `server.py`, in plain text |
| Items and answers | this browser's local storage |

Nothing else is stored, and nothing is sent anywhere except: the page you asked to read, the post reader above, the
picture host `pbs.twimg.com`, and your own model servers.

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

Nine tests, no internet needed. The page itself is not covered by tests: it was checked by hand in Chromium.

Tried against real servers on 2026-12-03: SGLang, vLLM, a llama.cpp-based server and Ollama, each shown a picture.
Run on Python 3.9.13, 3.12 and 3.13. Not tried: LM Studio, hosted APIs, Firefox, Safari.

## Licence

MIT. See `LICENSE`.
