# Architecture

The plugin is a Python package loaded by SearXNG, with packaged JavaScript, CSS,
and templates. It targets the Simple theme and builds answers from search snippets.
Integration tests run on every change against SearXNG `2026.9.19-e831fc2a1`,
the version the examples pin, and weekly against the newest SearXNG image.

After the first answer, the browser can continue the conversation with
follow-up questions; each one may trigger a fresh internal search.

```mermaid
sequenceDiagram
    participant B as Browser
    participant S as SearXNG plugin
    participant G as Generation service
    participant P as Provider adapter
    B->>S: Search ending in ?
    S-->>B: Results + overview shell + signed context
    B->>G: POST /ai-overview/stream
    G->>P: Prompt + selected evidence
    P-->>G: Normalized text events
    G-->>B: Sources, text deltas, signed continuation
    B->>G: Follow-up + signed continuation
    G->>P: Resolve follow-up and decide whether to search
    opt New evidence needed
        G->>S: Internal search, with overview plugin excluded
        S-->>G: Fresh results
    end
    G->>P: Conversation + evidence + question
    G-->>B: Stream next answer with its own citations
```

## Boundaries

- `plugin.py`: SearXNG lifecycle, query eligibility, initial result snapshot,
  and internal follow-up searches. SearXNG imports are confined to this module
  and the SearXNG HTTP transport implementation.
- `web.py`: Flask blueprint, request validation, signed state, streaming response,
  and packaged static assets. Can run in a development app without SearXNG.
- `evidence.py`: normalize and deduplicate HTTP(S) sources; bound snippet context.
- `service.py`: prompt construction, follow-up planning, evidence selection,
  normalized events, and successful conversation updates.
- `cache.py`: per-worker, in-memory cache of completed first answers.
- `limits.py`: request limits per reader and per instance, the signed reader
  cookie, and their counters in Valkey or worker memory.
- `providers/protocols.py`: one adapter per wire protocol (Chat Completions,
  Responses, Anthropic Messages, Gemini, and Ollama's native chat), each owning its
  options and their validation, auth headers, request body, framing, decoding, and
  completion rule. Adding a protocol means adding one class to `PROTOCOLS`.
- `providers/adapter.py`: `Provider` applies what every protocol shares: API-key
  and backend headers, the stream loop, invalid-event handling, and the output limit.
- `config.py`: YAML or environment configuration, shared profile validation,
  server-side credentials, and limits.
- `routing.py`: backend defaults, Go model/protocol routes, endpoint selection, and
  filtering options to the selected protocol, shared by initial configuration and
  signed selections.
- `catalog.py`: cached Go model discovery, documented protocol routes, and
  validation of model choices before signing a new conversation.
- `static/conversation.js`: request ordering, model selection, retry, cancellation,
  and signed continuation ownership, independent of the DOM. Selection and its
  restarted generation reserve one operation; only completed answers advance state.
- `static/overview.js`: DOM rendering, turn-specific citations, and controls derived
  from conversation state. Catalog loading can proceed alongside initial generation.
- `static/`: packaged browser modules and scoped theme-aware styles; no build step.

Profiles, sources, search options, conversations, turns, messages, and events use
typed dataclasses. Stream failures use typed exceptions. Browser modules are
packaged directly; there is no frontend build step.

## Result snapshot

`post_search` picks the first answer's sources from SearXNG's result container
while it is still open. `SearchWithPlugins` runs every plugin's `post_search` and
only then closes the container; closing ignores later `extend` calls and adds each
engine's score counters, and it is not idempotent. So the plugin never calls
`get_ordered_results()`, which closes an open container. It reads
`result_container.main_results_map`, scores each entry with
`searx.results.calculate_score` without storing the score, sorts best first
(stable on ties), and returns the panel as an `Answer` from `post_search`.

Sources follow plain score order. The page's order also groups results of the
same category, template and thumbnail presence (up to eight, within twenty
places), so a lower-scored result can sit higher on the page than in the
sources when results of different kinds are mixed. When they are all of one
kind, as in the fixture searches, the two orders are the same.

Follow-up retrieval runs a plain `Search`, which has no plugins and whose
container nothing else reads. The plugin closes it once, so its score counters
are recorded as for any search, and ranks it the same way, so the first answer
and follow-ups pick evidence by the same rule.

## State and authorization

The initial search creates a short-lived, signed envelope containing the query,
selected sources, search options, profile name, and random conversation ID.
After a successful answer, return a newly signed continuation containing a
bounded transcript and the most recent evidence. Never accept client-supplied
provider settings, source bundles, or assistant history independently of it.

The envelope is readable, not encrypted. It lives in page memory, never the URL
or persistent browser storage. It is a bearer capability and can be replayed
until expiration. Require same-origin JSON requests and bound request size,
turn count, generation time, output size, and per-worker concurrency. This fits
the private-instance target; public deployment would need shared admission
controls. Tokens use a purpose-specific signing salt and a configured secret.

Only complete answers advance conversation state. Cancellation or failure keeps
the last successful continuation for retry. Each displayed turn retains its own
source map; citations cannot silently change when follow-ups retrieve new pages.

## Providers and transport

| Profile backend | Initial protocol |
| --- | --- |
| OpenAI | Responses |
| Anthropic | Anthropic Messages |
| OpenRouter | Chat Completions |
| Local compatible server | Chat Completions |
| OpenCode Go | Chat Completions, Responses, or Anthropic Messages for the selected model |
| Gemini | Native streamed generateContent |
| Ollama | Native streamed chat |

Profiles declare model IDs explicitly. Extra provider parameters are restricted
so they cannot replace messages, streaming mode, endpoints, or model selection.
Credentials come from environment variable references. No automatic fallback.
Local inference never implicitly contacts a hosted model service.

`model_picker: true` adds a selector. `discover_models: true` on a Go profile
loads the public catalog through the same configured network without sending
API keys. The catalog lacks protocol metadata, so use documented model-to-protocol
mappings plus operator overrides. Unmapped models use Messages, which Go translates
for every model. A configured model missing from the catalog adds a warning.
Successful lists are cached per worker for five minutes; failed refreshes retain old/configured
choices with a warning and a short retry delay.

`POST /ai-overview/models` and `/select` require signed search state and same-origin
requests. Selection is allowed only from initial state and the server's choice
list; it returns a signed model/protocol and fresh conversation ID. The stream
endpoint never accepts an unsigned model or endpoint override. Local storage
holds only the chosen profile/model/thinking preference and the answer-cache browser ID.

HTTP transport is injectable: use SearXNG's network layer in the plugin to retain
its proxy/TLS policy, and HTTPX for standalone development and adapter testing.
SearXNG uses a configured `outgoing.networks.ai_overview` network to support
local HTTP endpoints without enabling HTTP for unrelated engine requests.
Both feed byte chunks into bounded incremental SSE/NDJSON parsers. A provider
must report successful completion; unexpected EOF is an interrupted answer.
Provider payloads and credentials are never included in browser errors.

## Follow-ups and budgets

Initial generation uses the existing search results without another search or
planning request. A follow-up makes a small planning request to the same profile,
asking for a standalone search query or a decision to reuse evidence. This uses
plain JSON text, not model tool calls. An invalid plan, or a planning request that
fails for a reason the answer request would not repeat, falls back to a bounded
search using the original query and follow-up. Configuration, context-limit,
authentication, and provider-limit errors end the turn instead. Limit retrieval
to one search per turn.

Generation owns one absolute monotonic deadline per turn, shared by planning
and answer requests. Retrieval receives the remaining allowance, capped by its
existing search timeout. Each stage checks the budget before starting, and late
completion cannot produce a signed continuation. Network adapters cap their I/O
timeouts to the remaining allowance when each request starts and check the deadline
between chunks. Blocking I/O can still take until its timeout to return; this is
cooperative enforcement, not immediate remote cancellation.

Use conservative UTF-8 byte budgets for prompt input, plus provider output-token
limits and explicit stream/output bounds. These are not exact tokenizer counts;
the operator must fit the profile to the chosen model. Do not truncate the latest
question or silently remove conversation turns: stop at the configured limit
and invite a new search. Context passed to the model retains source snapshots
for prior turns so old citation numbers remain interpretable.

## Answer cache

Completed first answers are kept in a per-worker, in-memory LRU cache
(`answer_cache_entries`, default 256; `answer_cache_ttl_seconds`, default 1800).
Nothing is written to disk, and a restart empties it. The key is a SHA-256 hash of
a random browser ID, the query, the pinned profile/model/protocol, the profile's
backend and resolved endpoint, the search language, the ordered sources including
snippets, the answer prompt, and the profile's `options` and `max_output_tokens`.
The conversation ID is excluded, because every reload mints a new one.

The browser ID is generated client-side and kept in local storage. Scoping the
key to it means a fast reply never reveals that another visitor recently ran the
same search. Requests without an ID (storage blocked) are never cached. Follow-ups
are never cached. Only answers that complete are stored; Stop, disconnects,
errors, and empty answers leave the cache unchanged.

A hit replays `sources`, one `text_delta`, and `done` with a freshly signed
continuation. Hits are checked before admission, so they are never refused as
busy. Regenerate sends `fresh: true`, which skips the lookup and replaces the
entry only after signing the continuation. `GenerationService.replay` and `run`
derive the key themselves; callers
pass only the browser ID and `fresh`. `AnswerCache.get`/`put` is the seam for a
shared store if per-worker hit rates prove too low. Hits and misses are logged at
debug level without keys.

## Request limits

`rate_limit` is off by default. When set, `GenerationService.run` calls
`Limiter.admit` once per turn, just before the turn's first provider request:
before follow-up planning, or for a first answer once it has evidence and fits
the input budget. Cache hits, busy refusals and suggestions never reach it.
Refusal is an `error` event with code `rate_limited`, which the browser shows
as a notice without Retry and never retries automatically.

The reader is the `ai_overview_reader` cookie, a random ID signed with the
signing secret (its own salt) and issued with the results page, or with the
stream response when it was missing. Without a valid cookie the reader is the
address in `request.remote_addr`, which SearXNG's ProxyFix has already resolved;
IPv6 addresses are grouped by /64. Counters are fixed windows: a reader's starts
at its first counted generation, and the instance's is the UTC day. The reader
is counted first; if the instance then refuses, the hit is undone only if
the reader's window still has its original expiry. `ValkeyCounter` compares
the expiry and decrements in one script. It uses SearXNG's Valkey client
(`SET NX EX`, `INCR`, `PTTL`, `PEXPIRETIME` in one transaction; keys prefixed `SearXNG_ai_overview_limit_` and holding HMACs);
`MemoryCounter` is per worker and is also the fallback when Valkey fails.

With limits on, `/suggest` requires a completed turn. A search token alone
returns no questions; the browser asks again with the continuation. Suggestions
started by `run` already follow admission and can still run alongside the answer.
Each generation gets a random ID signed into its continuation and kept with the
cached answer. Older continuations use the session and turn number. A separate
counter keyed by an HMAC of that ID allows two standalone attempts, including
failures. It covers the token lifetime plus the first answer's cache lifetime,
since a hit signs a fresh token. Workers also count shared admissions locally
so a Valkey outage cannot reset their own allowance.

## Browser contract

Use `fetch` with a POST body and streaming SSE response. Requests may include
the answer-cache `client` ID and `fresh`. Events are `status`,
`sources`, `text_delta`, `done`, and `error`; an `error` with code
`rate_limited` is a request-limit notice. A `done` event includes the next
signed continuation. AbortController handles Stop and page navigation.

Render a limited Markdown subset with DOM nodes: paragraphs, headings, lists,
emphasis, blockquotes, and code. Marked supplies the lexer; model-provided HTML
stays literal text, and Markdown links display only their labels. Validated
numeric citations become source links in prose, never in code. Code blocks offer
copy controls and syntax highlighting through vendored Highlight.js grammars,
each fetched from the instance when a block first needs it.
See [Markdown rendering](development.md#markdown-rendering) for dependency and
rendering details. Display partial answers on failure with an explicit status.
Screen readers receive status updates rather than announcements for every token.

## Summary interface

The panel inherits SearXNG's typography and theme colors. The initial answer
previews six lines (`--ai-preview-lines` in `overview.css`, which `overview.js`
reads) with its headings, lists, and code intact, fading out where it is cut;
the disclosure control expands longer answers. Each answer has its own source
list, and citations open the corresponding source snippet. The header provides
Stop, Copy, settings, and collapse controls; while the composer is shown, its
button is the only Stop. Collapsed, the panel shows one line of the first answer
as plain prose, without Markdown marks, citation numbers, or code. Settings allow
regeneration and, when enabled, model selection.

Tints, chips, and code blocks derive from the surface the panel sits on: Simple's
answer card (`--color-answer-background`), or the page in wide chat mode, where the
card steps aside. In dark styles the settings sheet sits a step lighter than the
card, with a light top edge, since a shadow does not show on a dark page.

Feedback sits where the reader is looking. Copy confirms on its own button. A
failure is marked in the status line, with Retry under it; stopping uses the
same place without the error mark. When part of an answer was written, both sit
under that text. Sources stay hidden until their answer has text.

Motion is limited to opacity, transform, and color, plus height for the two
disclosures. Streamed text fades in:
each delta re-renders the answer, so `overview.js` tracks the latest arrivals by
their offset in the rendered text and re-wraps them with the fade already under
way. The mark beside the title turns at a steady rate and breathes while an
answer is on its way; when it stops, it finishes its breath and quarter turn
instead of snapping to rest. It is an inline SVG star, symmetric about the
centre of the box it turns in, not a font glyph, whose ink sits off-centre and
would swing as it turns. The settings sheet grows from its toggle; opened
sources, new turns, the composer, and chat suggestions ease in. Show full answer
and the header's collapse control both animate the height (260 ms on
`--ai-ease`), restarting from the current height when reversed. A clicked
citation flashes its source briefly; keyboard focus draws an outline instead.
Under `prefers-reduced-motion: reduce` movement, text-button press scaling,
height changes, the turning mark, and the status sweep are off, streamed text is
not wrapped, and the sheet and arriving content use short opacity fades. Colour
changes stay, the citation flash among them; icon buttons keep their instant
press.

Entering or leaving chat mode is a view transition of the panel's own parts
(`chat-mode.js`, with the choreography in `chat-mode.css`). Its names and rules
apply only while `html.ai-chat-switch` is set, and none is given to SearXNG's
elements. The panel's title, Copy and settings buttons, and first answer travel
from one layout to the other in 280 ms on `--ai-ease`, and the answer's box
opens or folds as it goes. What only one layout shows leaves in the first
100 ms, and what arrives fades in from 60 ms, so the layouts never overlap; the
answer's own two pictures cross over in 100 ms under a slight blur. The old page
fades out over the new one, so the host's search bar and tabs hold still when
both layouts are at the top of the page, and fade with the rest otherwise. A
switch that is still moving turns back from where it is when General or Chat is
clicked again: the travel plays backwards, and each fade starts again from its
current value on the same ease-out. The page changes once the motion has
returned, and a turned-back exit returns to the thread's scroll position; a
switch that has landed is over, so the next click starts afresh. Escape, and a
back swipe the browser animates itself, switch at once, and another category
clicked during a switch ends it where it is and searches as usual. Where the
panel is off screen at either end, and under reduced motion, the page only fades
(150 ms). Browsers without view transitions switch instantly.

Text buttons, the Sources summary, and citation chips answer the press, not only
the release; on touch screens chips have a larger hit area than their drawn
shape. In forced-colors mode the icons drawn as masks (the Sources and model
chevrons, the error and limit marks) are painted in the text color.

The follow-up composer appears once the whole conversation is visible: after
expansion, or immediately when the first answer fits its preview. It is hidden
while the first answer streams, after Show less, and at the turn limit. Enter
sends and Shift+Enter adds a line. The composer stays editable while an answer
streams, and its send button becomes Stop. Each follow-up turn opens with a
hairline and its question, in the same column as the answer. Follow-up progress, errors, and Retry appear under that
turn's answer, and a follow-up that fails before any text returns its question
to the composer for editing. A follow-up that reuses the previous evidence
labels its sources "Same as above". Pending status text carries a light sweep
that reduced motion turns off. Starting a follow-up scrolls its question into view;
streaming never moves the page.

## Verification

`make check` includes dependency-free Node tests of the conversation interface,
using controlled fetch responses for selection/retry overlap, cancellation, saved
preferences, and token advancement. Python tests use a controlled clock for the
whole-turn deadline and exercise shared routing through configuration and selection.

Test fragmented UTF-8/stream frames, normal completion and truncation, timeouts,
token tampering/expiry, empty evidence, source sanitization, follow-up retrieval,
and browser cancellation. Exercise the real SearXNG integration with a local
mock provider before using live credentials. Fixtures cannot establish account
access or answer quality; the manual live provider check in
[Development](development.md#live-provider-check) sends one real request per
hosted backend.

## Sources

- [SearXNG plugin API](https://docs.searxng.org/dev/plugins/development.html)
- [OpenAI streaming](https://developers.openai.com/api/docs/guides/streaming-responses)
- [Anthropic Messages API](https://platform.claude.com/docs/en/api/messages/create)
- [Gemini generation API](https://ai.google.dev/api/generate-content)
- [Ollama chat API](https://docs.ollama.com/api/chat)
- [OpenRouter chat API](https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion)
- [OpenCode Go](https://opencode.ai/docs/go/)
