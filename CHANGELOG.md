# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Anthropic backend.** `backend: anthropic` (or `AI_OVERVIEW_BACKEND=anthropic`)
  calls the Claude API directly with the key in `ANTHROPIC_API_KEY`.
- **Request limits.** Optional `rate_limit` (or `AI_OVERVIEW_RATE_LIMIT_*`)
  limits overviews per reader over a window and for the whole instance per day.
  Cache hits are free. At a limit the panel shows a quiet notice with roughly
  when it resets; search results are unaffected. Readers are told apart by a
  signed browser cookie, else their address. Counts are shared through SearXNG's
  Valkey when it has one, and are per worker otherwise.

### Changed

- The 0.1.0 known limitation "no per-user rate or spending limits" now applies
  only while `rate_limit` is unset, which is still the default. A reader who
  clears cookies gets a new per-reader allowance; `instance_per_day` is the cap
  on the bill.

- The collapsed panel's one line reads as prose: no Markdown marks, citation
  numbers, or code.
- In Dark and Black, tints, chips, and code blocks lift off Simple's answer card
  instead of sinking below it, and the settings sheet sits above the card.
- Collapsing the panel glides like Show full answer instead of snapping.
- While a follow-up streams, the composer's button is the only Stop.
- On phones the settings sheet spans the panel, and it grows from its toggle.
- The Sources summary is a 44px target, chips have a larger touch area, and text
  buttons, chips, and the Sources summary answer the press.
- The activity mark turns steadily and settles when an answer ends. It is now a drawn star centred on its turn, so it no longer jumps as each turn restarts or when it stops.
- A clicked citation flashes its source instead of leaving an outline; keyboard
  focus keeps the outline.
- Reduced motion keeps short fades instead of switching every transition off.
- Entering and leaving chat mode moves the panel's header and first answer to
  their new place while the rest of the page steps aside, instead of
  crossfading two whole layouts. Clicking General or Chat mid-switch turns it
  back from where it is; Escape leaves chat at once.
- Forced-colors mode keeps the Sources and model chevrons and the error icon.

### Fixed

- Standalone and parallel suggestions share one concurrency limit. When full,
  suggestions are skipped without delaying answers.
- Local errors and stops before the first provider request leave the reader's
  allowance intact. A refused turn cannot undo a hit in a newer window.
- Retry after a failed Regenerate asks for a fresh answer. Failed follow-ups
  no longer show suggestions for the preceding answer.
- Provider headers honour case-insensitive names. Custom OpenCode Go endpoints
  work with the configured protocol, and Chat thinking Off clears the effort.
- Invalid endpoint credentials, ports and thinking budgets are rejected at
  startup. An empty Compose key no longer triggers a warning for keyless Ollama.
- Excessively nested JSON follows the usual fallback for planning, suggestions,
  model discovery and provider error details.
- With request limits on, replaying a chat token can no longer run up unlimited
  suggestion requests. Each completed turn allows two separate attempts.
- Regenerate keeps the previous cached answer if the new conversation is too
  large to sign.
- With Simple's Black style, code blocks use the dark syntax colours even when
  the browser prefers light.
- With Simple's Center alignment, chat mode on screens 1276px wide and up takes
  the same centred column as without it, with sources in the margin, instead of
  the narrow results column.
- In right-to-left locales, left-to-right answers, questions, sources and the
  composer keep their punctuation at the end of the sentence. Code blocks read
  left to right, and lists and quotes take their side from their own text. The
  panel's layout still mirrors.

## [0.1.0] - 2026-11-17

First release. The plugin adds an AI overview to SearXNG: end a search with `?`
and a cited answer streams in above the results, written from the returned
search snippets by a local model or a hosted provider.

### Added

- **Overview for questions.** First-page searches in the General category that
  end in `?` stream a short answer above the results, in the Simple theme's
  light and dark modes and on mobile.
- **Cited sources.** Numbered citations open the search snippet each claim was
  written from. The model receives only the question and the snippets chosen as
  sources.
- **Follow-ups and chat mode.** Readers can ask follow-up questions; each one
  may run a fresh search and keeps its own sources. Answers can be stopped,
  retried, or regenerated. Optional chat mode (`chat_mode: true`) turns the
  results page into a full-width conversation with up to three suggested next
  questions, and a search ending in `??` opens straight into it.
- **Model picker and thinking control.** Optionally let readers choose between
  configured models (`model_picker: true`) and how much the model thinks
  (`thinking_control: true`), sent in each protocol's own terms.
- **Backends.** Ollama, any OpenAI-compatible local server, OpenAI, Gemini,
  OpenRouter, and OpenCode Go. Configure one model with environment variables,
  or several profiles with an `overview.yml`. API keys stay on the server.
- **Answer cache.** Completed first answers are kept in server memory, by
  default for 30 minutes per browser, so repeating a search does not pay for a
  new generation. Regenerate always asks the model again.
- **Markdown and syntax highlighting.** Answers render Markdown with copyable
  code blocks, highlighted for 39 languages. The highlighter and each grammar
  are bundled and loaded from the instance only when an answer contains code.
- **Busy handling.** When a worker is at its limit of simultaneous generations,
  the browser retries a few times before offering a manual Retry.

### Known limitations

- Early-stage software for personal instances. Only the Simple theme is
  supported; other themes are unverified.
- Answers are written from search snippets, not full pages. A citation shows
  which source the model was given; it does not prove the claim is correct.
- Providers are tested against recorded responses, not live against every
  backend and model.
- There are no per-user rate or spending limits, only a per-worker cap on
  simultaneous generations, so a public instance can run up provider costs.
- A hosted provider receives the question and the chosen snippets even when
  SearXNG is self-hosted.

[Unreleased]: https://github.com/jacobabahn/ai-overview-searxng/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/jacobabahn/ai-overview-searxng/releases/tag/v0.1.0
