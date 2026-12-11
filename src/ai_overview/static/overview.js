import {copyText} from "./clipboard.js";
import {chatMode} from "./chat-mode.js";
import {Conversation} from "./conversation.js";
import {renderMarkdown} from "./markdown.js";
export {events} from "./conversation.js";

function validURL(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password;
  } catch { return false; }
}

export function renderCitations(element, text, sources) {
  const fragment = document.createDocumentFragment();
  const pattern = /\[(\d+(?:\s*,\s*\d+)*)\]/g;
  let offset = 0;
  for (const match of text.matchAll(pattern)) {
    fragment.append(document.createTextNode(text.slice(offset, match.index)));
    const ids = match[1].split(",").map(Number);
    const selected = ids.map(id => sources.find(source => source.id === id));
    if (selected.every(source => source && validURL(source.url))) {
      selected.forEach(source => {
        const link = document.createElement("a");
        link.href = source.url;
        link.textContent = String(source.id);
        link.dataset.sourceId = String(source.id);
        const host = new URL(source.url).hostname.replace(/^www\./, "");
        link.setAttribute("aria-label", `Source ${source.id}, ${host}: ${source.title}`);
        link.title = `${host}: ${source.title}`;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        fragment.append(link);
      });
    } else {
      fragment.append(document.createTextNode(match[0]));
    }
    offset = match.index + match[0].length;
  }
  fragment.append(document.createTextNode(text.slice(offset)));
  element.replaceChildren(fragment);
}

function sourceList(sources, repeated = false) {
  sources = sources.filter(source => validURL(source.url));
  const details = document.createElement("details");
  details.className = "ai-sources";
  const summary = document.createElement("summary");
  summary.textContent = `${sources.length} ${sources.length === 1 ? "source" : "sources"}`;
  const domains = document.createElement("span");
  domains.textContent = repeated ? "Same as above" : [...new Set(sources.map(s => new URL(s.url).hostname.replace(/^www\./, "")))].slice(0, 2).join(", ");
  summary.append(domains);
  const list = document.createElement("ol");
  // Numbers sit beside the titles, on the side the sources' own text starts from.
  list.dir = "auto";
  for (const source of sources) {
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = source.url;
    link.textContent = source.title;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const host = document.createElement("small");
    host.textContent = new URL(source.url).hostname;
    item.value = source.id;
    item.dataset.sourceId = String(source.id);
    item.tabIndex = -1;
    const snippet = document.createElement("p");
    snippet.textContent = source.snippet || "";
    item.append(link, host, snippet);
    list.append(item);
  }
  const provenance = document.createElement("p");
  provenance.className = "ai-provenance";
  provenance.textContent = "Based on search snippets";
  details.append(summary, provenance, list);
  return details;
}

function sameSources(sources, previous) {
  return Boolean(previous) && sources.length === previous.length &&
    sources.every((source, index) => source.id === previous[index].id && source.url === previous[index].url);
}

// Fades in text as it streams. Each delta re-renders the answer, so the latest
// arrivals are tracked by their offset in the rendered text and re-wrapped with
// their fade already under way; text older than the fade is left untouched.
const REVEAL_MS = 320;
function revealer() {
  let shown = 0;
  let batches = [];
  return answer => {
    const now = performance.now();
    const walker = document.createTreeWalker(answer, NodeFilter.SHOW_TEXT, {
      acceptNode: node => (node.parentElement.closest(".ai-code-block") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
    });
    const nodes = [];
    let total = 0;
    for (let node; (node = walker.nextNode());) {
      nodes.push({node, start: total});
      total += node.length;
    }
    batches = batches.filter(batch => now - batch.at < REVEAL_MS && batch.from < total);
    if (total > shown) batches.push({from: shown, at: now});
    shown = total;
    if (!batches.length) return;
    for (const {node, start} of nodes.reverse()) {
      if (start + node.length <= batches[0].from || !node.data.trim()) continue;
      // Split from the end so earlier offsets in this node stay valid.
      for (const batch of [...batches].reverse()) {
        const at = Math.max(batch.from - start, 0);
        if (at >= node.length) continue;
        const piece = at ? node.splitText(at) : node;
        const span = document.createElement("span");
        span.className = "ai-fresh";
        span.style.animationDelay = `${Math.round(batch.at - now)}ms`;
        piece.replaceWith(span);
        span.append(piece);
        if (!at) break;
      }
    }
  };
}

// The collapsed panel's one line: the rendered answer as plain prose, without
// citation chips or code. Copy still takes the raw Markdown.
const CHIP = "\uE000";
export function previewText(answer) {
  if (!answer) return "";
  const copy = answer.cloneNode(true);
  copy.querySelectorAll(".ai-code-block").forEach(node => node.remove());
  copy.querySelectorAll("a[data-source-id]").forEach(node => node.replaceWith(CHIP));
  // Blocks run together in textContent; keep a space where one ends.
  copy.querySelectorAll("p, li, h3, blockquote").forEach(node => node.append(" "));
  return copy.textContent
    // A chip's own space goes with it, so "light [1]." reads "light.".
    .replace(new RegExp(`\\s*${CHIP}+(?=[.,;:!?)\\]]|$)`, "g"), "")
    .replace(new RegExp(`\\s*${CHIP}+\\s*`, "g"), " ")
    .replace(/\s+/g, " ")
    .trim();
}

const THINKING_LABELS = {off: "Off", on: "On", low: "Low", medium: "Medium", high: "High"};

function mount(panel) {
  if (panel.dataset.mounted) return;
  panel.dataset.mounted = "true";
  const initialToken = panel.dataset.token;
  delete panel.dataset.token;
  let failedTurn;
  const status = panel.querySelector(".ai-status");
  const turns = panel.querySelector(".ai-turns");
  const rawAnswers = new WeakMap();
  const stop = panel.querySelector(".ai-stop");
  const retry = panel.querySelector(".ai-retry");
  const cancelWait = panel.querySelector(".ai-cancel-wait");
  const actions = panel.querySelector(".ai-actions");
  const form = panel.querySelector(".ai-follow-up");
  const input = form.querySelector("textarea");
  const submit = form.querySelector("button");
  const collapse = panel.querySelector(".ai-collapse");
  const more = panel.querySelector(".ai-more");
  const moreRow = panel.querySelector(".ai-more-row");
  const copy = panel.querySelector(".ai-copy");
  const copyStatus = panel.querySelector(".ai-copy-status");
  let expanded = false;
  // Whether the answer has text to copy; while a follow-up streams under the
  // composer, the header's Stop/Copy slot stays quiet.
  let copyReady = false;
  const content = panel.querySelector(".ai-content");
  // The header chevron's state, and its running height animation.
  let folded = false;
  let folding = null;
  const sparkle = panel.querySelector(".ai-sparkle");
  let copied;
  let disclosureAnimation;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  function cancelDisclosureAnimation() {
    disclosureAnimation?.cancel();
    disclosureAnimation = null;
  }
  function expand(value, animate = false) {
    const before = turns.getBoundingClientRect().height;
    cancelDisclosureAnimation();
    expanded = value;
    if (!value) turns.querySelectorAll(".ai-answer-revealed").forEach(answer => answer.classList.remove("ai-answer-revealed"));
    panel.dataset.expanded = String(value);
    updateDisclosure();
    const after = turns.getBoundingClientRect().height;
    if (animate && !reducedMotion.matches && Math.abs(after - before) > 1) {
      disclosureAnimation = turns.animate([
        {height: `${before}px`, overflow: "clip"},
        {height: `${after}px`, overflow: "clip"},
      ], {duration: 260, easing: "cubic-bezier(0.2, 0, 0, 1)"});
      disclosureAnimation.onfinish = () => {
        disclosureAnimation = null;
        if (!value && more.getBoundingClientRect().top < 0) more.scrollIntoView({block: "nearest"});
      };
    } else if (animate && !value && more.getBoundingClientRect().top < 0) {
      more.scrollIntoView({block: "nearest"});
    }
  }
  const previewLines = Number(getComputedStyle(panel).getPropertyValue("--ai-preview-lines")) || 5;
  function updateDisclosure() {
    const answer = turns.querySelector(".ai-answer");
    const clipped = Boolean(answer) && answer.scrollHeight > parseFloat(getComputedStyle(answer).lineHeight) * previewLines + 1;
    const hasConversation = turns.childElementCount > 1;
    // The preview fades out only when there is more below it.
    panel.dataset.clipped = String(clipped);
    moreRow.hidden = panel.dataset.chat === "true" || (!clipped && !hasConversation);
    more.setAttribute("aria-expanded", String(expanded));
    more.querySelector("span").textContent = expanded ? "Show less" : hasConversation ? "Show conversation" : "Show full answer";
    // Offer follow-ups only once the whole conversation is visible.
    form.hidden = !conversation.state.canFollowUp || (!expanded && !moreRow.hidden);
    copy.setAttribute("aria-label", hasConversation ? "Copy conversation" : "Copy answer");
    copy.title = copy.getAttribute("aria-label");
  }
  new ResizeObserver(() => {
    cancelDisclosureAnimation();
    updateDisclosure();
  }).observe(panel.querySelector(".ai-overview-header"));
  reducedMotion.addEventListener("change", () => {
    cancelDisclosureAnimation();
    finishFolding();
  });
  more.addEventListener("click", () => expand(!expanded, true));
  copy.addEventListener("click", async () => {
    const text = [...turns.querySelectorAll("article")].map(turn => {
      const answer = turn.querySelector(".ai-answer");
      const question = turn.querySelector(".ai-question")?.textContent;
      return [question, rawAnswers.get(answer) || ""].filter(Boolean).join("\n\n");
    }).join("\n\n");
    clearTimeout(copied);
    try {
      await copyText(text);
      copyStatus.textContent = "Answer copied.";
      copy.dataset.copied = "true";
      copied = setTimeout(() => delete copy.dataset.copied, 1600);
    } catch {
      delete copy.dataset.copied;
      copyStatus.textContent = "Could not copy. Select the answer text to copy it.";
      say(copyStatus.textContent, "error");
    }
  });
  // The status line: progress in a quiet tone, failures marked as such.
  function say(message, tone) {
    status.hidden = false;
    status.textContent = message;
    if (tone) status.dataset.tone = tone;
    else delete status.dataset.tone;
  }
  const optionsToggle = panel.querySelector(".ai-options-toggle");
  const options = panel.querySelector(".ai-options");
  const regenerate = panel.querySelector(".ai-regenerate");
  const preview = panel.querySelector(".ai-collapsed-preview");
  const applyModel = panel.querySelector(".ai-apply-model");
  const picker = panel.querySelector(".ai-model");
  const thinkingRow = panel.querySelector(".ai-thinking-settings");
  const thinkingScale = panel.querySelector(".ai-thinking");
  // The thinking levels a drafted model offers, as one scale; "Default" sends none.
  function renderThinking(choice, value) {
    const offered = choice?.thinking_levels || [];
    const chosen = offered.includes(value) ? value : "";
    thinkingScale.replaceChildren(...["", ...offered].map(level => {
      const option = document.createElement("label");
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "ai-summary-thinking";
      input.value = level;
      input.checked = level === chosen;
      option.append(input, level ? THINKING_LABELS[level] || level : "Default");
      return option;
    }));
    thinkingRow.hidden = !offered.length;
  }
  const thinkingValue = () => thinkingScale.querySelector("input:checked")?.value || "";
  const draftChoice = () => (picker.value === "" ? undefined : conversation.state.choices[Number(picker.value)]);
  function resetDraft() {
    if (!picker) return;
    const {choices, selected} = conversation.state;
    if (choices.length) picker.value = String(choices.findIndex(c => c.profile === selected.profile && c.model === selected.model));
    renderThinking(draftChoice(), selected.thinking);
    updateControls(conversation.state);
  }
  function closeOptions(restoreFocus = false) {
    options.hidden = true;
    optionsToggle.setAttribute("aria-expanded", "false");
    if (restoreFocus) optionsToggle.focus();
  }
  optionsToggle.addEventListener("click", () => {
    if (!options.hidden) return closeOptions(true);
    resetDraft();
    options.hidden = false;
    optionsToggle.setAttribute("aria-expanded", "true");
    options.focus({preventScroll: true});
  });
  options.querySelector(".ai-settings-close").addEventListener("click", () => closeOptions(true));
  document.addEventListener("focusin", event => {
    if (!options.hidden && !options.contains(event.target) && !optionsToggle.contains(event.target)) closeOptions();
  });
  // Captured, so a click that its target stops (chat mode's category row does) still
  // closes the settings in browsers that don't focus a button on click.
  document.addEventListener("click", event => {
    if (!options.hidden && !options.contains(event.target) && !optionsToggle.contains(event.target)) {
      closeOptions(options.contains(document.activeElement));
    }
  }, true);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !options.hidden) {
      event.preventDefault();
      event.stopPropagation();
      closeOptions(true);
    }
  }, true);
  panel.addEventListener("keydown", event => {
    // Keep the host's global Escape shortcut from moving focus to search.
    if (event.key === "Escape") event.stopPropagation();
  });
  const reloadModels = panel.querySelector(".ai-refresh-models");
  const modelStatus = panel.querySelector(".ai-model-status");
  const selectionKey = "searxng-ai-overview-model";
  let activeTurn;
  let previousSources = null;
  const conversation = new Conversation({
    token: initialToken,
    client: cacheClient(),
    selected: {profile: panel.dataset.profile, model: panel.dataset.model},
    endpoints: {stream: panel.dataset.endpoint, models: picker ? panel.dataset.modelsEndpoint : null, select: picker ? panel.dataset.selectEndpoint : null, suggest: panel.dataset.suggestEndpoint},
    onEvent: renderEvent,
    wantsSuggestions: () => chat.active(),
  });
  const chat = chatMode(panel, {
    expand,
    foldPanel: value => fold(value),
    panelFolded: () => folded,
    focusComposer: () => { if (!form.hidden) input.focus({preventScroll: true}); },
    suggest: options => conversation.suggest(options),
    suggestAhead: () => conversation.suggestAhead(),
    ask: question => {
      input.value = question;
      input.focus({preventScroll: true});
      form.requestSubmit();
    },
  });

  function updateControls(state) {
    panel.dataset.loading = String(state.phase === "streaming");
    const waiting = state.phase === "waiting";
    const cancelHadFocus = document.activeElement === cancelWait ||
      (document.activeElement === stop && stop.getAttribute("aria-label") === "Cancel waiting");
    settleSparkle(["starting", "streaming", "selecting"].includes(state.phase));
    panel.dataset.phase = state.phase;
    stop.setAttribute("aria-label", waiting ? "Cancel waiting" : "Stop generating");
    stop.title = waiting ? "Cancel waiting" : "Stop generating";
    cancelWait.hidden = !waiting;
    retry.hidden = !state.canRetry;
    retry.disabled = state.busy;
    updateSend(state);
    regenerate.disabled = state.busy;
    panel.querySelector(".ai-settings-busy").hidden = !state.busy;
    panel.querySelector(".ai-settings-busy").textContent = state.phase === "selecting"
      ? "Restarting overview…" : waiting ? "Cancel waiting to change models or restart."
        : "Wait for the answer to finish, or stop generating to restart.";
    updateDisclosure();
    // One Stop: the composer's button owns it while the composer is shown.
    const composerShown = !form.hidden && !folded;
    const stopping = state.phase === "streaming" || waiting;
    stop.hidden = !stopping || composerShown;
    copy.disabled = !copyReady || (stopping && composerShown);
    if (cancelHadFocus && !waiting) {
      if (!stop.hidden) stop.focus();
      else if (!retry.hidden && !retry.disabled) {
        if (folded) collapse.focus();
        else retry.focus();
      }
    }
    if (picker) {
      picker.disabled = state.busy || state.loadingModels || !state.choices.length;
      reloadModels.disabled = state.busy || state.loadingModels;
      thinkingRow.disabled = picker.disabled;
      const choice = picker.value === "" ? undefined : state.choices[Number(picker.value)];
      const modelChanged = choice && (choice.profile !== state.selected.profile || choice.model !== state.selected.model);
      const changed = modelChanged || (choice && (thinkingValue() || null) !== (state.selected.thinking ?? null));
      applyModel.hidden = !changed;
      regenerate.hidden = Boolean(changed);
      applyModel.disabled = picker.disabled || !choice || !changed;
      reloadModels.textContent = state.loadingModels ? "Refreshing…" : "Refresh list";
    }
  }

  // The activity mark turns while an answer is on its way (overview.css). When it
  // stops, the current breath and quarter turn finish instead of snapping to rest;
  // work that starts again meanwhile picks the turning back up where it is.
  function settleSparkle(spinning) {
    if (spinning) {
      if (sparkle.hasAttribute("data-settling")) {
        sparkle.getAnimations().forEach(animation => animation.effect.updateTiming({iterations: Infinity}));
        sparkle.removeAttribute("data-settling");
      }
      return;
    }
    if (sparkle.hasAttribute("data-settling")) return;
    const running = sparkle.getAnimations();
    if (!running.length) return;
    for (const animation of running) {
      const {duration} = animation.effect.getTiming();
      const elapsed = Number(animation.currentTime) || 0;
      // The turn may rest at any quarter (half its 180° iteration); the breath at its end.
      const step = animation.animationName === "ai-sparkle-turn" ? 0.5 : 1;
      animation.effect.updateTiming({iterations: Math.max(step, Math.ceil(elapsed / duration / step) * step)});
    }
    sparkle.setAttribute("data-settling", "");
    Promise.all(running.map(animation => animation.finished)).catch(() => {}).finally(() => {
      if (running.every(animation => animation.playState !== "running")) sparkle.removeAttribute("data-settling");
    });
  }

  function showConversation() {
    fold(false);
    optionsToggle.focus();
  }

  regenerate.addEventListener("click", async () => {
    closeOptions();
    showConversation();
    try { await conversation.restart(undefined, {fresh: true}); }
    catch (error) { say(error.message, "error"); }
  });

  if (picker) {
    picker.addEventListener("change", () => {
      renderThinking(draftChoice(), thinkingValue());
      updateControls(conversation.state);
    });
    thinkingScale.addEventListener("change", () => updateControls(conversation.state));
    reloadModels.addEventListener("click", () => conversation.loadModels());
    applyModel.addEventListener("click", async () => {
      const choice = conversation.state.choices[Number(picker.value)];
      if (applyModel.disabled || !choice) return;
      try {
        await conversation.restart({...choice, thinking: thinkingValue() || null});
      } catch (error) {
        modelStatus.textContent = error.message;
        updateControls(conversation.state);
        if (!options.hidden && document.activeElement === document.body) applyModel.focus();
      }
    });
  }
  // The header chevron folds the panel to one line. A click glides like Show full
  // answer: the panel's height follows, clipping the content as it goes, while the
  // content fades out under the preview line fading in at its final place, so the
  // fold is done when the height is. The content is hidden once it is out of sight.
  // Other callers (chat mode, restarts) fold or unfold at once.
  const HANDOFF = ["position", "left", "top", "width", "margin"];
  let contentFade = null;
  function showFolded(value) {
    content.hidden = value;
    preview.hidden = !value;
  }
  function finishFolding() {
    folding?.finish();
  }
  function endHandoff() {
    contentFade?.cancel();
    contentFade = null;
    HANDOFF.forEach(property => preview.style.removeProperty(property));
  }
  function fold(value, animate = false) {
    const from = panel.getBoundingClientRect().height;
    // A reversed fold carries on from the content's current fade.
    const contentOpacity = contentFade ? Number(getComputedStyle(content).opacity) : 1;
    folding?.cancel();
    folding = null;
    endHandoff();
    folded = value;
    collapse.setAttribute("aria-expanded", String(!folded));
    collapse.setAttribute("aria-label", folded ? "Expand overview" : "Collapse overview");
    collapse.title = folded ? "Expand overview" : "Collapse overview";
    preview.textContent = previewText(turns.querySelector(".ai-answer")) || status.textContent;
    const gliding = animate && !reducedMotion.matches;
    let to;
    if (folded && gliding && !content.hidden) {
      // Measure the folded panel with the content out of flow: hiding it, even for a
      // moment, would restart its entrance fade. The preview's place is measured too.
      content.style.position = "absolute";
      // Its entrance would offset the measured place; it starts once placed.
      preview.style.animation = "none";
      preview.hidden = false;
      to = panel.getBoundingClientRect().height;
      const box = panel.getBoundingClientRect();
      const spot = preview.getBoundingClientRect();
      const place = {left: spot.left - box.left - panel.clientLeft, top: spot.top - box.top - panel.clientTop, width: spot.width};
      content.style.position = "";
      preview.style.removeProperty("animation");
      // The preview takes its place over the content's first line while the content
      // fades out beneath it.
      Object.assign(preview.style, {position: "absolute", margin: "0", left: `${place.left}px`, top: `${place.top}px`, width: `${place.width}px`});
      contentFade = content.animate([{opacity: contentOpacity}, {opacity: 0}], {duration: 120, easing: "ease-out", fill: "forwards"});
    } else {
      showFolded(folded);
      if (!folded) updateDisclosure();
      to = panel.getBoundingClientRect().height;
      if (gliding && contentOpacity < 1) {
        contentFade = content.animate([{opacity: contentOpacity}, {opacity: 1}], {duration: 120, easing: "ease-out"});
      }
    }
    if (gliding && Math.abs(to - from) > 1) {
      const animation = folding = panel.animate([
        {height: `${from}px`, overflow: "clip"},
        {height: `${to}px`, overflow: "clip"},
      ], {duration: 260, easing: "cubic-bezier(0.2, 0, 0, 1)"});
      animation.onfinish = () => {
        if (folding !== animation) return;
        folding = null;
        if (folded) endHandoff();
        showFolded(folded);
        updateControls(conversation.state);
      };
    } else {
      endHandoff();
      showFolded(folded);
    }
    updateControls(conversation.state);
  }
  collapse.addEventListener("click", () => fold(!folded, true));
  stop.addEventListener("click", () => conversation.stop());
  cancelWait.addEventListener("click", () => conversation.stop());
  window.addEventListener("pagehide", () => conversation.stop());
  retry.addEventListener("click", () => conversation.retry());
  // While an answer streams, the composer stays editable and its button stops generation.
  function updateSend(state = conversation.state) {
    const stopping = state.phase === "streaming" || state.phase === "waiting";
    form.dataset.busy = String(stopping);
    const label = stopping ? stop.getAttribute("aria-label") : "Ask";
    submit.setAttribute("aria-label", label);
    submit.title = label;
    submit.disabled = !stopping && (state.busy || !input.value.trim());
  }
  input.addEventListener("input", () => updateSend());
  input.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    if (!conversation.state.busy) form.requestSubmit();
  });
  // A plain button keeps the host theme's submit-button styles off the composer.
  submit.addEventListener("click", () => {
    if (form.dataset.busy === "true") conversation.stop();
    else form.requestSubmit();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question || conversation.state.busy) return;
    input.value = "";
    conversation.run(question);
  });

  // Follow-ups dock the status and Retry under their own answer; this restores
  // the panel-level placement used by the first answer.
  function undock() {
    turns.before(status);
    turns.after(actions);
  }

  function beginTurn(question) {
    cancelDisclosureAnimation();
    undock();
    failedTurn?.remove();
    failedTurn = null;
    if (!question && !turns.childElementCount) {
      // A search that opened straight into chat mode stays fully shown.
      expand(panel.dataset.chat === "true");
      moreRow.hidden = true;
      copyReady = false;
    }
    if (question) expand(true);
    copyStatus.textContent = "";
    delete copy.dataset.copied;
    say(question ? "Preparing follow-up…" : "Reading search results…");
    const turn = document.createElement("article");
    if (question) {
      const heading = document.createElement("h3");
      heading.className = "ai-question";
      heading.textContent = question;
      turn.append(heading);
    }
    const answer = document.createElement("div");
    answer.className = "ai-answer";
    answer.addEventListener("focusin", () => {
      cancelDisclosureAnimation();
      answer.classList.add("ai-answer-revealed");
    });
    turn.append(answer);
    // Follow-up progress and errors belong to their own turn, not the panel top.
    if (question) turn.append(status, actions);
    answer.addEventListener("click", event => {
      const link = event.target.closest("a[data-source-id]");
      if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const details = turn.querySelector(".ai-sources");
      const item = details?.querySelector(`li[data-source-id="${link.dataset.sourceId}"]`);
      if (!item) return;
      event.preventDefault();
      details.open = true;
      item.focus();
    });
    turns.append(turn);
    activeTurn = {turn, answer, text: "", sources: [], question, reveal: revealer()};
    if (question) turn.scrollIntoView({block: "nearest", behavior: reducedMotion.matches ? "auto" : "smooth"});
  }

  function renderEvent(event, state) {
    if (event.name === "text_delta") copyReady = true;
    chat.update(state);
    updateControls(state);
    if (event.name === "models_loading") modelStatus.textContent = "Loading models…";
    if (event.name === "models_error") modelStatus.textContent = event.data.message;
    if (event.name === "models") {
      picker.replaceChildren();
      for (const [index, choice] of state.choices.entries()) {
        const option = document.createElement("option");
        option.value = String(index);
        option.textContent = `${choice.profile} / ${choice.model}`;
        option.selected = choice.profile === state.selected.profile && choice.model === state.selected.model;
        picker.append(option);
      }
      renderThinking(draftChoice(), state.selected.thinking);
      modelStatus.textContent = event.data.warnings.join(" ");
      updateControls(state);
    }
    if (event.name === "reset") {
      undock();
      previousSources = null;
      turns.replaceChildren();
      activeTurn = failedTurn = null;
      input.value = "";
      if (picker) {
        const thinking = state.selected.thinking;
        panel.querySelector(".ai-current-model").textContent =
          `Answering with ${state.selected.model}${thinking ? `, thinking ${(THINKING_LABELS[thinking] || thinking).toLowerCase()}` : ""}.`;
        picker.value = String(state.choices.findIndex(c => c.profile === state.selected.profile && c.model === state.selected.model));
        renderThinking(draftChoice(), thinking);
        try { localStorage.setItem(selectionKey, JSON.stringify(state.selected)); } catch { /* Storage is optional. */ }
        updateControls(state);
      }
      closeOptions();
      showConversation();
    }
    if (event.name === "turn_start") beginTurn(event.data.question);
    if (event.name === "waiting") {
      const {attempt, maxAttempts, delay} = event.data;
      say(`AI Summary is busy. Trying again in ${delay / 1000} seconds (${attempt} of ${maxAttempts}).`);
      if (!activeTurn?.text) preview.textContent = status.textContent;
    }
    if (event.name === "status") say(event.data.message);
    if (event.name === "sources") {
      activeTurn.sources = event.data.sources;
      const details = sourceList(activeTurn.sources, Boolean(activeTurn.question) && sameSources(activeTurn.sources, previousSources));
      if (details.querySelector("li")) activeTurn.turn.append(details);
    }
    if (event.name === "text_delta") {
      cancelDisclosureAnimation();
      status.hidden = true;
      activeTurn.text += event.data.text;
      rawAnswers.set(activeTurn.answer, activeTurn.text);
      renderMarkdown(activeTurn.answer, activeTurn.text, activeTurn.sources, renderCitations, {complete: false});
      if (!reducedMotion.matches) activeTurn.reveal(activeTurn.answer);
      updateDisclosure();
      preview.textContent = previewText(turns.querySelector(".ai-answer"));
    }
    if (event.name === "turn_done") {
      renderMarkdown(activeTurn.answer, activeTurn.text, activeTurn.sources, renderCitations);
      // The last words keep fading in across this final render.
      if (!reducedMotion.matches) activeTurn.reveal(activeTurn.answer);
      if (activeTurn.answer === turns.querySelector(".ai-answer")) preview.textContent = previewText(activeTurn.answer);
      delete status.dataset.tone;
      status.textContent = state.canFollowUp ? "" : "Start a new search to continue.";
      if (!state.canFollowUp) turns.after(status);
      status.hidden = state.canFollowUp;
      previousSources = activeTurn.sources;
    }
    if (event.name === "turn_error") {
      // Stopping is the reader's own doing, not a failure.
      say(event.data.message, event.data.stopped ? "stopped" : event.data.code === "rate_limited" ? "limit" : "error");
      if (!activeTurn.text) preview.textContent = status.textContent;
      // What went wrong, and Retry, sit under whatever was written; a follow-up
      // already has them docked there.
      if (activeTurn.text) activeTurn.answer.after(status, actions);
      failedTurn = activeTurn.turn;
      // Let a follow-up that produced nothing be edited and asked again.
      if (activeTurn.question && !activeTurn.text && !input.value.trim()) {
        input.value = activeTurn.question;
        updateSend(state);
      }
    }
    if (event.name === "state" && !state.busy && activeTurn) {
      updateDisclosure();
      if (activeTurn.question && !form.hidden && (document.activeElement === document.body || form.contains(document.activeElement))) input.focus();
    }
  }

  let saved;
  try { saved = JSON.parse(localStorage.getItem(selectionKey) || "null"); } catch { /* Storage is optional. */ }
  conversation.start(saved).catch(error => {
    if (error.name !== "AbortError") say(error.message, "error");
  });
}

// Random per-browser ID that scopes the server's answer cache; without storage,
// requests carry no ID and are never cached.
function cacheClient() {
  const key = "searxng-ai-overview-client";
  try {
    let id = localStorage.getItem(key);
    if (!/^[0-9a-f]{32}$/.test(id || "")) {
      // getRandomValues, unlike randomUUID, also works on plain-HTTP LAN instances.
      id = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
      localStorage.setItem(key, id);
    }
    return id;
  } catch {
    return undefined;
  }
}

// iOS Safari applies :active (the panel's press feedback) only on pages that
// listen for touches.
document.addEventListener("touchstart", () => {}, {passive: true});
document.querySelectorAll(".ai-overview").forEach(mount);
