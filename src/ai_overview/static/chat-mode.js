// Chat mode: a client-side "Chat" entry in SearXNG's category row that turns the
// results page into a full-width conversation with the AI Summary. It is not a
// server category: the signed continuation lives only in page memory, so a real
// navigation would lose the conversation. Entering pushes a history entry so Back
// exits; nothing is written to the URL, and a reload returns to normal results.
// What gets hidden while chatting is decided in chat-mode.css.

const HISTORY_KEY = "aiOverviewChat";
// Ionicons chatbubble-outline (MIT), in the same icon set and stroke as the host's.
const ICON = '<svg viewBox="0 0 512 512" class="ionicon sxng-icon-set-big" aria-hidden="true"><path d="M87.48 380c1.2-4.38-1.43-10.47-3.94-14.86a42.63 42.63 0 0 0-2.54-3.8 199.81 199.81 0 0 1-33-110C47.64 139.09 140.72 48 255.82 48 356.2 48 440 117.54 459.57 209.85a199 199 0 0 1 4.43 41.64c0 112.41-89.49 204.93-204.59 204.93-18.31 0-43-4.6-56.47-8.37s-26.92-8.77-30.39-10.11a31.14 31.14 0 0 0-11.13-2.07 30.7 30.7 0 0 0-12.08 2.43L81.5 467.23a16.48 16.48 0 0 1-4.78 1.26 9.81 9.81 0 0 1-9.75-9.85 16.17 16.17 0 0 1 .6-3.33Z" fill="none" stroke="currentColor" stroke-linecap="round" stroke-miterlimit="10" stroke-width="32px"/></svg>';

const SEND_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5m-6 6 6-6 6 6"/></svg>';
const MAX_NOTES = 4;
const inactive = {update() {}, active: () => false};

// `expand(value)` sets the panel's disclosure and `foldPanel(value)` its header
// chevron, which `panelFolded()` reads; `focusComposer()` moves focus to
// the follow-up composer when it is shown, without scrolling to it. `suggest()`
// resolves to next questions for the latest answer, `suggestAhead()` starts them
// while an answer is still being written, and `ask(question)` sends one.
export function chatMode(panel, {expand, foldPanel, panelFolded, focusComposer, suggest, suggestAhead, ask}) {
  const row = document.getElementById("categories_container");
  // Opt-in: the operator enables chat mode with `chat_mode: true`.
  if (panel.dataset.chatMode !== "true" || !row || document.getElementById("ai-chat-tab")) return inactive;
  const root = document.documentElement;
  const turns = panel.querySelector(".ai-turns");

  const tab = document.createElement("button");
  tab.type = "button";
  tab.id = "ai-chat-tab";
  tab.className = "category category_button";
  tab.setAttribute("aria-pressed", "false");
  tab.innerHTML = `${ICON}<div class="category_name">chat</div>`;
  const general = row.querySelector('button[name="category_general"]');
  if (general) general.after(tab);
  else row.append(tab);

  // Wide screens show each turn's sources open in a margin beside its answer.
  const wide = window.matchMedia("(min-width: 64rem)");
  const typed = document.querySelector("#q")?.defaultValue.trim() || "";
  // A search ending in "??" opens straight into chat mode.
  let openWhenReady = /\?\?$/.test(typed);
  const query = typed.replace(/\?{2,}$/, "?");
  function annotate() {
    if (!active()) return;
    const first = turns.querySelector(":scope > article");
    if (query && first && !first.querySelector(".ai-chat-query")) {
      const heading = document.createElement("h3");
      heading.className = "ai-chat-query";
      heading.textContent = query;
      first.prepend(heading);
    }
    let previous = "";
    for (const details of turns.querySelectorAll(".ai-sources")) {
      // A turn that reused the previous turn's sources keeps them folded.
      const sources = [...details.querySelectorAll("li a")].map(link => link.href).join(" ");
      const repeated = sources === previous;
      previous = sources;
      if (wide.matches && !repeated && !details.open) {
        details.open = true;
        details.dataset.chatOpened = "true";
      } else if (!wide.matches && details.dataset.chatOpened) {
        details.open = false;
        delete details.dataset.chatOpened;
      }
      // The margin shows one line of each snippet; the whole of it is a hover away.
      details.querySelectorAll("li p:not([title])").forEach(snippet => (snippet.title = snippet.textContent));
      const turn = details.closest("article");
      if (details.open) fold(details, turn);
    }
  }
  // The margin keeps the first four sources an answer cites and folds the rest, so a
  // long source list does not push the next question far down. It folds from the start
  // and refolds as an answer streams, so notes only ever appear as they are cited.
  function fold(details, turn) {
    const citations = [...turn.querySelectorAll(".ai-answer a[data-source-id]")].map(link => link.dataset.sourceId);
    const kept = new Set([...new Set(citations)].slice(0, MAX_NOTES));
    const items = [...details.querySelectorAll("li")];
    const extra = items.filter(item => !kept.has(item.dataset.sourceId));
    // A single leftover note takes no more room than the control that would fold it.
    const folding = extra.length >= 2;
    items.forEach(item => item.classList.toggle("ai-chat-extra", folding && extra.includes(item)));
    let more = details.querySelector(".ai-chat-more");
    if (!folding) {
      more?.remove();
      details.removeAttribute("data-chat-expanded");
      return;
    }
    if (!more) {
      more = document.createElement("button");
      more.type = "button";
      more.className = "ai-chat-more";
      more.setAttribute("aria-expanded", "false");
      more.addEventListener("click", () => {
        const expanded = more.getAttribute("aria-expanded") !== "true";
        more.setAttribute("aria-expanded", String(expanded));
        details.toggleAttribute("data-chat-expanded", expanded);
        label(more);
      });
      details.querySelector("ol").after(more);
    }
    more.dataset.count = extra.length;
    more.dataset.shown = kept.size;
    label(more);
  }
  function label(more) {
    const count = Number(more.dataset.count);
    const sources = count === 1 ? "source" : "sources";
    if (more.getAttribute("aria-expanded") === "true") more.textContent = "Fewer sources";
    else more.textContent = Number(more.dataset.shown) ? `${count} more ${sources}` : `Show ${count} ${sources}`;
  }
  function unannotate() {
    turns.querySelectorAll(".ai-chat-query, .ai-chat-more").forEach(element => element.remove());
    turns.querySelectorAll(".ai-chat-extra").forEach(item => item.classList.remove("ai-chat-extra"));
    turns.querySelectorAll(".ai-sources li p[title]").forEach(snippet => snippet.removeAttribute("title"));
    turns.querySelectorAll(".ai-sources[data-chat-expanded]").forEach(details => details.removeAttribute("data-chat-expanded"));
    turns.querySelectorAll(".ai-sources[data-chat-opened]").forEach(details => {
      details.open = false;
      delete details.dataset.chatOpened;
    });
    cite(null);
  }
  // New turns and their sources arrive while chatting; ignore streamed text.
  new MutationObserver(records => {
    if (records.some(record => [...record.addedNodes].some(node => node.matches?.("article, .ai-sources")))) annotate();
  }).observe(turns, {childList: true, subtree: true});
  wide.addEventListener("change", annotate);

  let cited = [];
  function cite(link) {
    cited.forEach(element => element.classList.remove("ai-chat-cited"));
    cited = [];
    const selector = link && `.ai-sources li[data-source-id="${link.dataset.sourceId}"]`;
    let turn = link?.closest("article");
    let note = turn?.querySelector(selector);
    // A turn whose sources are folded as "Same as above" points at the open note above.
    while (note && !note.closest("details").open && (turn = turn.previousElementSibling)) {
      const earlier = turn.querySelector(selector);
      if (earlier?.querySelector("a")?.href === note.querySelector("a")?.href) note = earlier;
    }
    if (note) cited = [link, note];
    cited.forEach(element => element.classList.add("ai-chat-cited"));
  }
  const citation = event => (active() && wide.matches ? event.target.closest?.(".ai-answer a[data-source-id]") : null);
  turns.addEventListener("pointerover", event => cite(citation(event)));
  turns.addEventListener("focusin", event => cite(citation(event)));
  turns.addEventListener("pointerleave", () => cite(null));
  // Following a citation to a folded note unfolds its list first, so the note can take focus.
  turns.addEventListener("click", event => {
    const link = event.target.closest?.(".ai-answer a[data-source-id]");
    const note = link?.closest("article")?.querySelector(`.ai-sources li.ai-chat-extra[data-source-id="${link.dataset.sourceId}"]`);
    const more = note?.closest("details").querySelector(".ai-chat-more[aria-expanded='false']");
    more?.click();
  }, true);

  // Suggested next questions sit between the latest answer and the composer, set
  // like the thread's own questions so they read as the turn that could come next.
  const suggestions = document.createElement("div");
  suggestions.className = "ai-chat-suggestions";
  suggestions.hidden = true;
  suggestions.innerHTML = '<p class="ai-sr-only" id="ai-chat-suggestions-label">Ask next</p><ul role="list" aria-labelledby="ai-chat-suggestions-label"></ul>';
  panel.querySelector(".ai-follow-up").before(suggestions);
  suggestions.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (button) ask(button.textContent);
  });
  let suggestedFor = null;
  let pendingSuggestions = null;
  function clearSuggestions() {
    pendingSuggestions?.abort();
    pendingSuggestions = null;
    suggestions.hidden = true;
    suggestions.querySelector("ul").replaceChildren();
  }
  async function offerSuggestions() {
    // One request per completed answer, and only while chatting.
    const answer = turns.lastElementChild;
    if (!suggest || !active() || !answer || suggestedFor === answer) return;
    suggestedFor = answer;
    const request = pendingSuggestions = new AbortController();
    const questions = await suggest({signal: request.signal});
    if (request !== pendingSuggestions || turns.lastElementChild !== answer) return;
    pendingSuggestions = null;
    const list = suggestions.querySelector("ul");
    list.replaceChildren(...questions.map(question => {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = question;
      // The composer's send arrow: choosing a suggestion asks it right away.
      button.insertAdjacentHTML("beforeend", SEND_ICON);
      item.append(button);
      return item;
    }));
    suggestions.hidden = !questions.length;
  }

  // Chat mode can open while the first answer streams; sending a follow-up and
  // suggestions wait until the conversation can continue.
  let canFollowUp = false;
  let refolding = false;
  let focusWhenReady = false;
  let busy = false;
  let saved = null;
  // What the page shows: the saved state behind its chat layout, or null for
  // results. It lags `saved` while a switch that turned back is still on screen.
  let shown = null;
  let chatScroll = 0;
  // The categories chat returns to (General), as of the latest entry.
  let home = [];
  // Leaving chat steps back past its history entry, and that step arrives later.
  let steppingBack = false;
  const active = () => saved !== null;

  // Switching modes reflows the whole page. A view transition carries the panel's
  // header and first answer from one layout to the other while the rest of the
  // page steps aside (chat-mode.css has the choreography). The mode itself changes
  // synchronously, so a second click or key cannot enter or leave twice, and a
  // switch still on screen turns back from where it is instead of starting over.
  //
  // A switch (`switching`) goes through these phases, and a turn (General or Chat
  // clicked again) moves it as shown:
  //   capturing  The browser is taking its picture; the page has not changed yet.
  //              A turn only changes which change, if any, the page will get.
  //              → moving once the page changes, or landed if it was turned back.
  //   moving     The page has changed and the motion plays toward it.
  //              A turn → reversing, keeping the change back for later.
  //              The motion ending → landed.
  //   reversing  The motion plays back toward where it started.
  //              A turn → moving. Back at the start → landed.
  //   landed     The change still owed (`apply`) has been made, a transition still
  //              running is skipped (its picture matches the page) and the switch
  //              is over: a later swap starts a new one. land() is the one place
  //              this happens, from any phase; Escape and other categories land at
  //              once.
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const header = panel.querySelector(".ai-overview-header");
  // The switch's fades (chat-mode.css) and their curve.
  const FADES = new Set(["ai-chat-leave", "ai-chat-arrive", "ai-chat-blur-leave", "ai-chat-blur-arrive"]);
  const FADE_EASE = "cubic-bezier(0.23, 1, 0.32, 1)";
  let switching = null;
  function onScreen(element) {
    const box = element.getBoundingClientRect();
    return box.height > 0 && box.bottom > 0 && box.top < window.innerHeight;
  }
  function swap(apply, direction, {instant = false} = {}) {
    if (switching) turn(switching, apply, instant);
    else if (instant || !document.startViewTransition) apply();
    else switching = start(apply, direction);
  }
  function start(apply, direction) {
    // The panel travels only between two places on screen; otherwise, and under
    // reduced motion, the page fades from one layout to the other.
    const travel = !reducedMotion.matches && onScreen(header);
    root.classList.add("ai-chat-switch");
    root.dataset.aiChatSwitch = travel ? direction : "fade";
    // Answers set each block's direction from its text; the first one decides
    // which side the travelling answer is pinned to.
    const text = turns.querySelector(":scope > article > .ai-answer > *") || turns;
    root.dataset.aiChatSwitchText = getComputedStyle(text).direction;
    // `row` is where the category row is drawn while the old page is the picture on top.
    const run = {phase: "capturing", apply, row: boxes(), moves: null, fades: null, hold: null, turns: 0};
    run.transition = document.startViewTransition(() => {
      const change = run.apply;
      run.apply = null;
      if (run.phase !== "capturing") return;
      if (!change) return land(run);
      change();
      run.phase = "moving";
      if (travel && !onScreen(header)) root.dataset.aiChatSwitch = "fade";
    });
    run.transition.ready.then(() => {
      if (run.phase === "landed") return;
      const animations = document.getAnimations().filter(animation =>
        animation.effect?.target === root && animation.effect.pseudoElement?.startsWith("::view-transition"));
      run.moves = animations.filter(animation => !FADES.has(animation.animationName));
      run.fades = animations.filter(animation => FADES.has(animation.animationName)).map(animation => {
        const frames = animation.effect.getKeyframes().map(({opacity, filter}) =>
          (filter === undefined ? {opacity} : {opacity, filter}));
        const [from, to] = [frames[0], frames.at(-1)];
        return {animation, from, to, pseudo: animation.effect.pseudoElement, quick: animation.animationName.includes("blur")};
      });
      if (run.phase === "reversing") play(run);
    }, () => {});
    // Played to its end, or skipped by the browser, the switch lands; the
    // transition is over then, so there is nothing to skip.
    run.transition.finished.finally(() => land(run, {settled: true}));
    return run;
  }
  function turn(run, apply, instant) {
    if (run.phase === "capturing") run.apply = run.apply ? null : apply;
    else if (run.phase === "moving") Object.assign(run, {phase: "reversing", apply});
    else if (run.phase === "reversing") Object.assign(run, {phase: "moving", apply: null});
    if (instant) land(run);
    else if (run.moves) play(run);
  }
  function land(run, {settled = false} = {}) {
    if (run.phase === "landed") return;
    run.phase = "landed";
    const change = run.apply;
    run.apply = null;
    change?.();
    // Landing early, the rest of the transition is skipped. Once it has settled it
    // must not be: skipping a finished transition on a page being left crashes
    // Chromium's renderer.
    if (!settled) run.transition.skipTransition();
    run.hold?.cancel();
    // The fades started on a turn would outlast it and hold the next switch's pictures.
    run.fades?.forEach(fade => fade.animation.cancel());
    if (switching !== run) return;
    switching = null;
    root.classList.remove("ai-chat-switch");
    delete root.dataset.aiChatSwitch;
    delete root.dataset.aiChatSwitchText;
  }
  // Plays the motion toward the way the switch is now heading, from the frame on screen.
  function play(run) {
    const count = ++run.turns;
    const back = run.phase === "reversing";
    // The travel runs back on its own curve, which is soft at both ends.
    run.moves.forEach(animation => animation.reverse());
    // A fade played backwards would ease in, so each starts again from where it
    // is, on the same ease-out: what goes leaves in 100ms, and what returns
    // arrives from 30ms, a shorter handoff than going forward since the parts
    // that go are already on their way out.
    const now = run.fades.map(fade => getComputedStyle(root, fade.pseudo));
    run.fades.forEach((fade, index) => {
      const target = back ? fade.from : fade.to;
      const from = {opacity: now[index].opacity, ...(target.filter !== undefined && {filter: now[index].filter})};
      const arriving = Number(target.opacity) > Number(from.opacity);
      const timing = root.dataset.aiChatSwitch === "fade" ? {duration: 150, delay: 0}
        : fade.quick || !arriving ? {duration: 100, delay: 0} : {duration: 200, delay: 30};
      fade.animation.cancel();
      fade.animation = root.animate([from, target], {pseudoElement: fade.pseudo, easing: FADE_EASE, fill: "both", ...timing});
    });
    // Holds the transition open until the motion is done; a second, far longer
    // than any switch, so a page never stays held.
    run.hold ??= root.animate([{opacity: 1}, {opacity: 1}], {pseudoElement: "::view-transition", duration: 1000});
    run.hold.currentTime = 0;
    Promise.all([...run.moves, ...run.fades.map(fade => fade.animation)].map(animation => animation.finished)).then(() => {
      if (count !== run.turns || run.phase === "landed") return;
      if (run.phase === "reversing") land(run);
      else {
        run.hold.cancel();
        run.hold = null;
      }
    }, () => {});
  }

  function enter({fromHistory = false, instant = false} = {}) {
    if (active()) return;
    // A switch turned back before it left the chat layout keeps what it saved.
    saved = shown || {
      scroll: window.scrollY,
      selected: [...row.querySelectorAll(".selected")],
      expanded: panel.dataset.expanded === "true",
      collapsed: panelFolded(),
      turns: turns.childElementCount,
    };
    const state = saved;
    home = state.selected;
    // Turning back a switch that is leaving chat returns to the thread where it was.
    const resume = switching !== null && shown === null;
    if (!fromHistory) {
      focusWhenReady = !canFollowUp || busy;
      // Back in before the step back arrived: the entry is pushed again once it has.
      if (!steppingBack) history.pushState({...history.state, [HISTORY_KEY]: true}, "");
      // The chat entry restores its own scroll position: the host theme scrolls
      // smoothly, and the browser's restoration would glide across the reflow.
      history.scrollRestoration = "manual";
    }
    // Entered mid-answer: its suggestions can be written while it finishes.
    if (busy) suggestAhead?.();
    swap(() => {
      shown = state;
      state.selected.forEach(button => button.classList.remove("selected"));
      tab.classList.add("selected");
      tab.setAttribute("aria-pressed", "true");
      root.dataset.aiChat = "true";
      panel.dataset.chat = "true";
      foldPanel(false);
      expand(true);
      annotate();
      if (canFollowUp && !busy) offerSuggestions();
      // Forward returns to where the thread was left; a fresh entry starts at its top.
      window.scrollTo({top: fromHistory || resume ? chatScroll : 0, behavior: "instant"});
      if (!fromHistory) focusComposer();
    }, "enter", {instant});
  }

  function exit({fromHistory = false, instant = false} = {}) {
    if (!active()) return;
    const previous = saved;
    saved = null;
    focusWhenReady = false;
    if (shown) chatScroll = window.scrollY;
    swap(() => {
      shown = null;
      tab.classList.remove("selected");
      tab.setAttribute("aria-pressed", "false");
      previous.selected.forEach(button => button.classList.add("selected"));
      delete root.dataset.aiChat;
      delete panel.dataset.chat;
      unannotate();
      // An unchanged conversation returns to its previous disclosure; new turns stay open.
      const unchanged = turns.childElementCount === previous.turns;
      expand(unchanged ? previous.expanded : true);
      if (unchanged && previous.collapsed) foldPanel(true);
      window.scrollTo({top: previous.scroll, behavior: "instant"});
    }, "exit", {instant});
    if (!fromHistory && history.state?.[HISTORY_KEY] && !steppingBack) {
      steppingBack = true;
      history.back();
    }
  }

  // While a switch is on screen, Chromium gives every click to the page's root
  // rather than to what is under the pointer. A click on the category row, where
  // it is drawn (on the old page while that is the picture on top, otherwise on
  // the new one), is passed on to its button.
  function boxes() {
    return [...row.querySelectorAll("button")].map(button => ({button, box: button.getBoundingClientRect()}));
  }
  root.addEventListener("click", event => {
    if (!switching || event.target !== root) return;
    // Until the transition is ready the old page is what is on screen, and its
    // pictures can't be read yet: Chromium's renderer crashes on that read.
    const old = !switching.moves || Number(getComputedStyle(root, "::view-transition-old(root)").opacity) >= 0.5;
    const hit = (old ? switching.row : boxes()).find(({box}) =>
      event.clientX >= box.left && event.clientX < box.right && event.clientY >= box.top && event.clientY < box.bottom);
    if (!hit) return;
    // The category chat returns to turns the switch back while chat is the mode;
    // after leaving, a second click on it belongs to the same gesture and is let go.
    if (home.includes(hit.button)) {
      if (active()) hit.button.click();
      return;
    }
    // Any other category ends the switch where it is and does what it does at rest.
    if (hit.button !== tab) land(switching);
    hit.button.click();
  });
  // Chat switches modes, and the previously selected category (General) leaves
  // chat mode instead of searching again. Both stop here: SearXNG's own category
  // handler would move the selection itself, and a switch turned back before the
  // page changed makes no change that would put it right.
  row.addEventListener("click", event => {
    const button = event.target.closest("button");
    const leave = active() && saved.selected.includes(button);
    if (button !== tab && !leave) return;
    event.preventDefault();
    event.stopPropagation();
    if (button === tab && !active()) enter();
    else exit();
  }, true);
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !active() || event.defaultPrevented || event.isComposing) return;
    // Leave Escape to the host's own fields, such as search autocomplete.
    if (!panel.contains(event.target) && event.target.closest?.("input, textarea, select, [contenteditable]")) return;
    event.preventDefault();
    event.stopPropagation();
    // A key press is answered at once, without the switch's motion.
    exit({instant: true});
  }, true);
  window.addEventListener("popstate", event => {
    if (steppingBack) {
      steppingBack = false;
      if (active()) history.pushState({...history.state, [HISTORY_KEY]: true}, "");
      return;
    }
    // A browser that animated the step itself (a back swipe) has already shown it.
    const instant = event.hasUAVisualTransition === true;
    if (event.state?.[HISTORY_KEY]) enter({fromHistory: true, instant});
    else exit({fromHistory: true, instant});
  });
  // A reload starts with normal results, so drop a chat entry inherited from before it.
  if (history.state?.[HISTORY_KEY]) {
    history.replaceState({...history.state, [HISTORY_KEY]: false}, "");
    history.scrollRestoration = "auto";
  }

  return {
    // Whether chatting, as of the latest switch; the page catches up when its motion ends.
    active,
    update(state) {
      canFollowUp = state.canFollowUp;
      busy = state.busy;
      if (openWhenReady) {
        openWhenReady = false;
        enter();
      }
      if (!busy) annotate();
      // While an answer streams, refold its notes once the new text is on the page.
      else if (!refolding) {
        refolding = true;
        requestAnimationFrame(() => {
          refolding = false;
          annotate();
        });
      }
      if (busy || !canFollowUp) clearSuggestions();
      else offerSuggestions();
      // Entered before the answer finished: the composer takes focus once it appears.
      if (focusWhenReady && canFollowUp && !busy) {
        focusWhenReady = false;
        if (active() && [document.body, tab].includes(document.activeElement)) focusComposer();
      }
    },
  };
}
