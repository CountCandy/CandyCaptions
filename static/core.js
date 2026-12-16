// Shared helpers: DOM building, the API, tabs, themes, live events and the rock-candy bar.

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

// Fold-out sections (<details>) that stay as you left them. A page rebuilds its cards whenever a value changes, and
// a rebuilt fold-out would snap shut; one made with { keep: 'a name' } remembers whether it was open.
// Each name must belong to one fold-out on the page at a time. Shared by several (one per image, say), closing one
// is undone by the others: each open one reports "open" again when it is put back on the page.
const KEPT_OPEN = new Map();

function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
        if (key === 'keep') {
            if (KEPT_OPEN.get(value)) el.setAttribute('open', '');
            el.addEventListener('toggle', () => KEPT_OPEN.set(value, el.open));
            continue;
        }
        if (value === false || value == null) continue;
        if (key === 'class') el.className = value;
        else if (key === 'html') el.innerHTML = value;
        else if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
        else if (key === 'value') el.value = value;
        else if (value === true) el.setAttribute(key, '');
        else el.setAttribute(key, value);
    }
    const add = (child) => {
        if (child == null || child === false) return;
        if (Array.isArray(child)) child.forEach(add);
        else el.append(child.nodeType ? child : document.createTextNode(String(child)));
    };
    children.forEach(add);
    if (tag === 'input' && el.type === 'range') rangeFill(el);
    return el;
}

// Rebuild part of a page without losing your place: the box you were in keeps the focus, what you had typed in it
// and the cursor. `rebuild` replaces what is inside `container`; the new controls must come in the same order.
function keepFocus(container, rebuild) {
    const controls = () => (container ? [...container.querySelectorAll('input, select, textarea, button, summary')] : []);
    const active = document.activeElement, at = container && container.contains(active) ? controls().indexOf(active) : -1;
    const typed = at >= 0 && ['INPUT', 'TEXTAREA'].includes(active.tagName) && !['checkbox', 'radio'].includes(active.type)
        ? { value: active.value, start: active.selectionStart, end: active.selectionEnd } : null;
    const scroll = window.scrollY;
    rebuild();
    const now = at >= 0 ? controls()[at] : null;
    if (now && now.tagName === active.tagName) {
        if (typed && now.type === active.type) {
            now.value = typed.value;
            try { now.setSelectionRange(typed.start, typed.end); } catch { /* number boxes have no selection */ }
        }
        now.focus({ preventScroll: true });
    }
    if (window.scrollY !== scroll) window.scrollTo({ top: scroll });
}

// A slider shows how far along it is: the part of the track before the knob is colored.
function rangeFill(input) {
    const min = input.min === '' ? 0 : Number(input.min), max = input.max === '' ? 100 : Number(input.max);
    const at = max > min ? ((Number(input.value) - min) / (max - min)) * 100 : 0;
    input.style.setProperty('--fill', `${Math.min(100, Math.max(0, at))}%`);
}
document.addEventListener('input', (event) => { if (event.target.type === 'range') rangeFill(event.target); });

// --- The parts of the style and layout guide. Tabs build these with the helpers, never by hand. ---

let partCount = 0;

// A label, its control and one sentence of help, from top to bottom. The label is tied to the control.
// `plain` is a candy name's plain name, shown in muted text after the label.
function field(label, control, { help = null, plain = null, attrs = {} } = {}) {
    const target = control && control.matches && control.matches('input, select, textarea') ? control
        : control && control.querySelector ? control.querySelector('input, select, textarea') : null;
    if (target && !target.id) target.id = `part-${++partCount}`;
    return h('div', { ...attrs, class: ['field', attrs.class].filter(Boolean).join(' ') },
        h('label', { for: target ? target.id : null }, label, plain ? h('span', { class: 't-plain' }, plain) : null),
        control,
        help ? h('div', { class: 't-help' }, help) : null);
}

// A checkbox ('checkbox') or radio button ('radio'), drawn by the app, with its help under the label.
// Use it for a setting that is saved with the card's button, or one of several long choices.
function choice(kind, label, { help = null, checked = false, disabled = false, onchange = null, name = null, value = null, title = null } = {}) {
    return h('label', { class: 'choice', title },
        h('input', { type: kind === 'radio' ? 'radio' : 'checkbox', checked, disabled, name, value, onchange }),
        h('span', null, label),
        help ? h('span', { class: 't-help' }, help) : null);
}

// A switch: a setting that applies the moment it is clicked.
function toggle(label, { checked = false, disabled = false, onchange = null, title = null } = {}) {
    return h('label', { class: 'switch', title },
        h('input', { type: 'checkbox', role: 'switch', checked, disabled, onchange }),
        h('span', null, label));
}

// Two to four options, or a way to switch between views. `options` is [[value, label], ...].
// Only the chosen segment changes look here; what the click changes on the page is up to `onchange`.
function segmented(options, value, onchange, { label = null, disabled = false } = {}) {
    const group = h('div', { class: 'seg', role: 'group', 'aria-label': label });
    for (const [key, text] of options) {
        group.append(h('button', { type: 'button', 'data-value': String(key), 'aria-pressed': String(key === value), disabled,
            onclick: (event) => {
                for (const button of group.children) button.setAttribute('aria-pressed', String(button === event.currentTarget));
                if (onchange) onchange(key);
            } }, text));
    }
    return group;
}

// A message from the app: what happened in bold, then what to do next. Kinds: info, ok, warn, error.
function notice(kind, bold, text = null) {
    return h('div', { class: `notice ${kind}`, role: kind === 'error' || kind === 'warn' ? 'alert' : 'status' },
        bold ? h('b', null, bold) : null, bold && text ? ' ' : null, text);
}

// A status: a color and a mark, never color alone. Kinds: ok (✓), warn (!), bad (×), info (no mark).
const CHIP_MARKS = { ok: '✓', warn: '!', bad: '×' };
// With an onclick it is a button, so it can be reached with Tab and used with Enter or Space.
function chip(kind, text, attrs = {}) {
    const mark = CHIP_MARKS[kind];
    return h(attrs.onclick ? 'button' : 'span', { type: attrs.onclick ? 'button' : null, ...attrs, class: ['chip', kind, attrs.onclick ? 'clickable' : null, attrs.class].filter(Boolean).join(' ') },
        mark ? `${mark} ` : null, text);
}

// A plain fact, with no color: "28 tags", "121 words", or one of the tagger's tags. Clickable the same way.
function tag(text, attrs = {}) {
    return h(attrs.onclick ? 'button' : 'span', { type: attrs.onclick ? 'button' : null, ...attrs, class: ['tag', attrs.onclick ? 'clickable' : null, attrs.class].filter(Boolean).join(' ') }, text);
}

// replaceChildren that skips null and false and flattens arrays, like h() does,
// so a render can write `condition ? node : null` without printing "null".
const nativeReplaceChildren = Element.prototype.replaceChildren;
Element.prototype.replaceChildren = function (...children) {
    return nativeReplaceChildren.apply(this, children.flat(Infinity).filter((child) => child != null && child !== false));
};

// A candy label with its plain name underneath: puns never hide meaning.
const candy = (name, plain) => [name, h('span', { class: 'plain' }, plain)];

const App = {
    settings: null, backends: {}, caps: {},
    dataset: { open: false, recent: [] },
    wordlists: null,
    run: null, tab: null, tabs: {},
};

// A caption with each sentence the code checks flagged marked, and what tripped it on hover. The checks only
// flag: the caption is shown exactly as the model wrote it.
const CHECK_NAMES = { banned: 'banned words', hedge: 'hedges', side: 'left or right', format: 'format' };
// `apples`: the caption check's flags (Bad Apples). The words its critic quoted are marked too, in another color.
function markFlags(caption, flags, apples) {
    const out = [];
    let at = 0;
    for (const flag of flags || []) {
        const start = caption.indexOf(flag.sentence, at);
        if (start < 0) continue;
        out.push(markQuotes(caption.slice(at, start), apples));
        out.push(h('mark', { title: flag.kinds.map((kind) => `${CHECK_NAMES[kind]}: ${flag.found[kind].join(', ')}`).join('; ') }, markQuotes(flag.sentence, apples)));
        at = start + flag.sentence.length;
    }
    out.push(markQuotes(caption.slice(at), apples));
    return out;
}

// Text for finding a quote in a caption: one case and one kind of quotation mark, the same length as the text.
const plainQuotes = (text) => String(text).toLowerCase().replace(/["'“”‘’`«»]/g, "'");
// Where a quoted phrase sits in a text: [start, end], or null.
function findQuote(text, quote) {
    const wanted = plainQuotes(quote || '').trim().replace(/^'+|[' .,]+$/g, '');
    const start = wanted ? plainQuotes(text).indexOf(wanted) : -1;
    return start < 0 ? null : [start, start + wanted.length];
}
function markQuotes(text, apples) {
    const spots = (apples || []).filter((f) => f.source === 'critic' && f.quote).map((f) => [findQuote(text, f.quote), f]).filter(([spot]) => spot)
        .sort((a, b) => a[0][0] - b[0][0]);
    if (!spots.length) return text;
    const out = [];
    let at = 0;
    for (const [[start, end], f] of spots) {
        if (start < at) continue;
        out.push(text.slice(at, start), h('mark', { class: 'apple', title: `Caption check, ${APPLE_KIND(f.kind)}: ${f.why}` }, text.slice(start, end)));
        at = end;
    }
    out.push(text.slice(at));
    return out;
}

// Bad Apples (the caption check): how its findings are named and drawn, wherever a caption is shown.
const APPLE_KINDS = { hallucination: 'not in the image', major_omission: 'major omission', short: 'short caption', other: 'other' };
const APPLE_KIND = (kind) => APPLE_KINDS[kind] || kind;
const APPLE_VERDICTS = { flagged: ['bad', 'flagged'], glance: ['warn', 'worth a glance'], clean: ['ok', 'clean'] };
function appleFlag(f, onfind) {
    const quoted = f.source === 'critic' && f.quote;
    return h('li', null,
        chip(f.severity === 'high' ? 'bad' : 'warn', `${f.severity} · ${APPLE_KIND(f.kind)}`, { title: f.source === 'code' ? 'Found by code: the caption and a tag disagree. Either one may be the mistake.' : 'Reported by the critic model' }), ' ',
        quoted ? (onfind ? h('a', { href: '#', class: 'apple-quote', title: 'Find these words in the caption', onclick: (e) => { e.preventDefault(); onfind(f.quote); } }, h('q', null, f.quote)) : h('q', null, f.quote)) : null, quoted ? ' ' : null, f.why,
        f.loose ? h('span', { class: 't-meta' }, ' The quoted words are not in the caption, so this was made low.') : null,
        f.sheet ? h('span', { class: 't-meta' }, ` ${f.sheet}`) : null);
}
// One caption's check, as a block under the caption. `more`: buttons for the end of its first line.
function appleBlock(found, { onfind = null, more = null } = {}) {
    if (!found) return null;
    if (found.stale) return h('p', { class: 't-meta apple-stale' }, 'The caption has changed since it was checked, so the check\'s findings are not shown. Check it again in Candy Factory (Run), step 7.');
    const [kind, word] = APPLE_VERDICTS[found.verdict] || APPLE_VERDICTS.clean;
    const high = found.flags.filter((f) => f.severity === 'high'), low = found.flags.filter((f) => f.severity !== 'high');
    return h('div', { class: `apple-block ${found.verdict}` },
        h('div', { class: 'spread' },
            h('span', null, h('b', null, 'Caption check'), h('span', { class: 't-plain' }, 'Bad Apples'), ' ', chip(kind, word)),
            h('span', { class: 'row' }, h('span', { class: 't-meta' }, [found.model || 'code only', found.seconds ? `${found.seconds} s` : null].filter(Boolean).join(' · ')), more)),
        found.error ? notice('error', found.error) : null,
        high.length ? h('ul', { class: 'apple-flags' }, high.map((f) => appleFlag(f, onfind))) : null,
        low.length ? (high.length ? h('details', null, h('summary', { class: 't-meta' }, `${low.length} smaller ${low.length === 1 ? 'thing' : 'things'} worth a glance`), h('ul', { class: 'apple-flags' }, low.map((f) => appleFlag(f, onfind))))
            : h('ul', { class: 'apple-flags' }, low.map((f) => appleFlag(f, onfind)))) : null,
        !found.error && !found.flags.length ? h('p', { class: 't-help' }, 'Nothing was reported.') : null);
}


// The word lists: the Leave-Out Jars' tags and the tag groups. Edited at the bottom of Recipe Box (Prompts).
App.loadWordlists = async function () {
    App.wordlists = (await api('/api/wordlists')).wordlists;
};

async function api(path, method = 'GET', body) {
    const options = { method, headers: {} };
    if (body !== undefined) {
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
    }
    let response;
    try {
        response = await fetch(path, options);
    } catch (err) {
        throw new Error('CandyCaption is not answering. Is its window still open?');
    }
    if (!response.ok) {
        let detail = `Something went wrong (${response.status}).`;
        try { detail = (await response.json()).detail || detail; } catch (err) { /* not JSON */ }
        throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    }
    return response.json();
}

function toast(message, isError = false) {
    const el = h('div', { class: 'toast' + (isError ? ' error' : '') }, message);
    $('#toasts').append(el);
    setTimeout(() => el.remove(), isError ? 9000 : 4000);
}

// Run an action from a button: disable it meanwhile and show any error in plain words.
async function act(button, fn) {
    const label = button ? button.textContent : '';
    if (button) button.disabled = true;
    try {
        return await fn();
    } catch (err) {
        toast(err.message, true);
        return undefined;
    } finally {
        if (button && button.isConnected) { button.disabled = false; button.textContent = label; }
    }
}

function debounce(fn, ms = 500) {
    let timer = null;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
}

// Save a text box when you leave it, and also when something edits it from outside the box.
// A spelling extension such as LanguageTool can apply its fix after the box has lost focus. The browser
// sends no `change` for that, so without this the corrected text would show on screen and never be saved.
// Nothing is saved while you are still typing in the box, so the page never redraws under the cursor.
function keepSaved(area, save) {
    let last = area.value;
    const run = () => {
        if (area.value === last) return;
        last = area.value;
        save(area.value);
    };
    const late = debounce(run, 400);
    area.addEventListener('change', run);
    area.addEventListener('blur', run);
    area.addEventListener('input', () => { if (document.activeElement !== area) late(); });
    return area;
}

// --- Flags and health badges: each has an icon as well as a color ---
const HEALTH_ICONS = {
    too_small: '▫', unreadable: '✗', sideways: '⟳', transparency: '◌', extreme_shape: '▭',
    stale_caption: '⌛', exact_duplicate: '⧉', near_duplicate: '≈', missing_files: '∅', too_many_tokens: '⇥', name_clash: '⚑',
};

function healthChip(check, detail, withPlain = false) {
    const info = (App.dataset.health_checks || {})[check] || { name: check, candy: check, why: '' };
    return h('span', { class: 'chip ' + (check === 'unreadable' ? 'bad' : 'health'), title: `${info.name}: ${detail || info.why}` },
        HEALTH_ICONS[check] || '!', ' ', info.candy, withPlain ? h('span', { class: 'plain' }, info.name.toLowerCase()) : null);
}


// A browser reuses a picture it has already loaded for the same address, whatever the server says.
// Image numbers start again in every dataset, so each address also carries the dataset and the
// file's version; a different dataset or a replaced file is then a different address.
const imageVersions = new WeakMap();
function thumbUrl(id, size = 'thumb') {
    const dataset = App.dataset || {};
    let version = '';
    if (dataset.open) {
        if (!imageVersions.has(dataset)) imageVersions.set(dataset, new Map(dataset.images.map((image) => [image.id, image.v])));
        version = `&v=${dataset.id}-${imageVersions.get(dataset).get(id) || ''}`;
    }
    return `/api/image/${id}?size=${size}${version}`;
}



function overlay(content, { center = false, onclose } = {}) {
    const close = () => { wrap.remove(); document.removeEventListener('keydown', onKey, true); if (onclose) onclose(); };
    const onKey = (event) => { if (event.key === 'Escape') { event.stopPropagation(); close(); } };
    const wrap = h('div', { class: 'overlay' + (center ? ' center' : ''), onmousedown: (event) => { if (event.target === wrap) close(); } }, content);
    document.addEventListener('keydown', onKey, true);
    document.body.append(wrap);
    return close;
}

// Names compare the way people read them: "ta (2)" before "ta (16)".
const byName = (a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });

// Show one image large. `actions` are extra buttons for the place it was opened from.
// With `hint`, the viewer also has the image's Hint box: { value, onsave(text) }.
function viewImage(id, rel, actions = [], hint = null) {
    let close = () => {};
    const buttons = actions.map(([label, fn]) => h('button', { class: 'quiet small', onclick: () => { close(); fn(); } }, label));
    close = overlay(h('div', { class: 'modal', style: 'width:min(1500px,100%)' },
        h('div', { class: 'spread', style: 'margin-bottom:10px' }, h('b', null, rel),
            h('span', { class: 'row' }, buttons, h('button', { class: 'quiet small', onclick: () => close() }, 'Close'))),
        hint ? hintBox(id, hint.value, hint.onsave, { style: 'margin-bottom:10px' }, true) : null,
        h('img', { class: 'zoom', src: thumbUrl(id, 'full'), alt: rel })), { center: true });
}

// The Hint box: one line telling the model what is in this image. It is sent to the model as fact
// whenever the image is captioned, and saved the moment you click away.
function hintBox(id, value, onsave, attrs = {}, picks = false) {
    const status = h('span', { class: 'plain' }, 'telling the model what is in this image');
    const area = keepSaved(h('textarea', {
        rows: 4, value: value || '', spellcheck: 'true', 'aria-label': 'Hint for this image',
        placeholder: 'An elf girl sits on a tree stump and plays an ocarina.',
    }), (text) => act(null, async () => {
        const saved = (await api(`/api/image/${id}/note`, 'PUT', { text })).note;
        status.textContent = saved ? 'saved; used the next time this image is captioned' : 'cleared';
        if (onsave) onsave(saved);
    }));
    return h('div', attrs, h('label', null, 'Hint', status), area, picks ? hintPicks(area) : null);
}

// Quick picks under a hint box (owner, 15 December): the standard things a hint says, one click each. A click
// writes the phrase into the hint as a short sentence of its own, and a second click takes it out again. Only a
// sentence that is exactly the phrase counts, so anything typed by hand is left alone. The box saves the same way
// as when it is typed in.
// The categories, each tag's description and the owner's example images come from the app (hintpicks.py) and are
// edited in Recipe Box (Prompts). A category says which of its picks replace each other: the whole row, some of
// them (the shot sizes), or none. Hovering over a pick for a second shows its description and example image.
let hintPickData = null;
function loadHintPicks(again = false) {
    if (again || !hintPickData) hintPickData = api('/api/hintpicks').catch((err) => { hintPickData = null; throw err; });
    return hintPickData;
}
const hintPickKey = (tag) => String(tag).toLowerCase().replace(/_/g, ' ').replace(/\s+/g, ' ').trim();

// The one popup, shared by every pick: it waits a second, then shows next to the button until the pointer leaves.
let hintPop = null, hintPopTimer = null;
function hideHintPop() {
    clearTimeout(hintPopTimer);
    if (hintPop) hintPop.hidden = true;
}
function showHintPop(button, tag, data) {
    if (!button.isConnected) return;
    if (!hintPop) {
        hintPop = h('div', { class: 'hint-pop', role: 'tooltip', hidden: true });
        document.body.append(hintPop);
        window.addEventListener('scroll', hideHintPop, true);
    }
    const note = data.notes[hintPickKey(tag)], image = data.images[hintPickKey(tag)];
    hintPop.replaceChildren(
        image ? h('img', { src: image, alt: `Example of ${tag}` }) : null,
        h('b', null, tag),
        h('p', null, note || 'No description yet.'),
        image ? null : h('p', { class: 't-meta' }, 'No example image. Add your own in Recipe Box (Prompts), under "Quick picks for hints".'));
    hintPop.hidden = false;
    const at = button.getBoundingClientRect(), box = hintPop.getBoundingClientRect();
    const left = Math.max(8, Math.min(at.left, window.innerWidth - box.width - 8));
    const below = at.bottom + 8, top = below + box.height > window.innerHeight - 8 ? Math.max(8, at.top - box.height - 8) : below;
    hintPop.style.left = `${left}px`;
    hintPop.style.top = `${top}px`;
}
function hintPopOn(button, tag, data) {
    const wait = () => { clearTimeout(hintPopTimer); hintPopTimer = setTimeout(() => showHintPop(button, tag, data), 1000); };
    button.addEventListener('mouseenter', wait);
    button.addEventListener('focus', wait);
    for (const gone of ['mouseleave', 'blur', 'click']) button.addEventListener(gone, hideHintPop);
}
const hintPickRx = (phrase) => new RegExp(`(^|[.!?\\n]\\s*)${phrase.replace(/[.*+?^${}()|[\]\\-]/g, '\\$&')}\\s*(\\.+|$|(?=\\n))`, 'i');
function hintPickSet(text, group, phrase) {
    const had = hintPickRx(phrase).test(text);
    let out = text;
    for (const other of group) out = out.replace(hintPickRx(other), (m, lead) => lead);
    out = out.replace(/[ \t]{2,}/g, ' ').replace(/\n\s*\n/g, '\n').replace(/^[\s.]+/, '').trim();
    if (had) return out;
    if (out && !/[.!?]$/.test(out)) out += '.';
    return `${out ? `${out} ` : ''}${phrase[0].toUpperCase()}${phrase.slice(1)}.`;
}
function hintPicks(area) {
    const box = h('div', { class: 'hint-picks', role: 'group', 'aria-label': 'Quick picks for the hint' });
    loadHintPicks().then((data) => {
        const buttons = [];
        const show = () => buttons.forEach(([button, phrase]) => button.setAttribute('aria-pressed', String(hintPickRx(phrase).test(area.value))));
        box.replaceChildren(...data.categories.filter((c) => c.tags.length).map((c) => h('div', { class: 'hint-pick-row' }, h('span', { class: 't-meta' }, c.name),
            h('div', { class: 'hint-pick-tags' }, c.tags.map((phrase) => {
                // The picks this one replaces: the whole row, the listed ones it belongs to, or only itself.
                const some = c.group.map(hintPickKey);
                const swaps = c.one === 'all' ? c.tags : c.one === 'some' && some.includes(hintPickKey(phrase)) ? c.tags.filter((t) => some.includes(hintPickKey(t))) : [phrase];
                const button = tag(phrase, { disabled: area.disabled, 'aria-label': `${phrase}: write it into the hint, or take it out again`, onclick: () => {
                    area.value = hintPickSet(area.value, swaps, phrase);
                    area.dispatchEvent(new Event('change', { bubbles: true }));
                    show();
                } });
                hintPopOn(button, phrase, data);
                buttons.push([button, phrase]);
                return button;
            })))));
        area.addEventListener('input', show);
        show();
    }).catch(() => { box.replaceChildren(h('span', { class: 't-meta' }, 'The quick picks could not be loaded.')); });
    return box;
}

// What is worth putting in a hint: the few things a vision model reliably gets wrong. From the owner's tests.
const HINT_TIPS = [
    ['Angle and crop', 'from above, strong low angle, from behind, cropped at mid-thigh'],
    ['Gaze, when it is not obvious', 'looking at viewer, or: looking at the monitor (not at viewer)'],
    ['Color traps and lighting', 'cream sweater tinted warm by firelight; red speech bubbles with white text; strictly black and white'],
    ['Unusual anatomy and shapes', 'four arms (upper clasped, lower folded); folded mermaid tail (not wings or pants)'],
    ['Who is who', 'left girl (blonde, recurve bow) looks at the right girl (white hair, kyudo outfit)'],
    ['A quick "not"', 'black bow hairband (not rabbit ears); arms empty behind her back (not holding paper)']];
// Shown once, in Pantry (Images), where the hints are written.
function hintTip() {
    return h('details', { class: 'hint-tip', keep: 'pantry-hint-tip' }, h('summary', null, 'What makes a good hint?'),
        h('p', null, 'One to three short phrases are enough. Skip what the model sees anyway (hair color, plain clothing, a standard pose) and spend the words here:'),
        h('ul', null, HINT_TIPS.map(([what, example]) => h('li', null, h('b', null, what), ': ', example))));
}

// A box for typing a tag, with Danbooru tags offered underneath as you type. Up and Down pick one, Enter or a click
// takes it, Escape closes the list. `onpick(tag)` is called with the tag taken, or with what was typed.
// Several tags can be typed with commas between them: the list offers tags for the one being typed (the part after
// the last comma), and taking one finishes that part and sends the whole line.
function tagInput({ imageId = 0, placeholder = 'add tags by hand, with commas between them', label = 'Add a tag', onpick, attrs = {} }) {
    const list = h('ul', { class: 'tag-suggest', role: 'listbox', hidden: true });
    let items = [], at = -1, asked = 0;
    const close = () => { list.hidden = true; items = []; at = -1; input.setAttribute('aria-expanded', 'false'); };
    const before = () => { const cut = input.value.lastIndexOf(','); return cut < 0 ? '' : `${input.value.slice(0, cut + 1)} `; };
    const take = (picked) => {
        const value = (picked ? before() + picked : input.value).trim().replace(/^,+|,+$/g, '').trim();
        if (!value) return;
        close(); input.value = ''; onpick(value);
    };
    const draw = () => {
        list.replaceChildren(...items.map((item, n) => h('li', { role: 'option', class: n === at ? 'on' : '', 'aria-selected': n === at ? 'true' : 'false',
            onmousedown: (e) => { e.preventDefault(); take(item.tag); } },
            h('span', null, item.tag), h('span', { class: 't-meta' }, [item.kind, item.count >= 1000 ? `${Math.round(item.count / 1000)}k` : String(item.count)].filter(Boolean).join(' · ')))));
        list.hidden = !items.length;
        input.setAttribute('aria-expanded', items.length ? 'true' : 'false');
    };
    const ask = debounce(async () => {
        const typed = input.value.slice(input.value.lastIndexOf(',') + 1).trim(), mine = ++asked;
        if (typed.length < 2) { close(); return; }
        try {
            const found = (await api(`/api/tags/suggest?q=${encodeURIComponent(typed)}&id=${imageId}`)).tags;
            if (mine !== asked || document.activeElement !== input) return;
            items = found; at = -1; draw();
        } catch (err) { close(); }
    }, 120);
    // Spell checking stays on: a tag typed by hand is words, and a misspelled one is a tag no model knows.
    const input = h('input', { type: 'text', placeholder, spellcheck: 'true', autocomplete: 'off', role: 'combobox', 'aria-autocomplete': 'list', 'aria-expanded': 'false', 'aria-label': label, ...attrs,
        oninput: ask, onblur: () => setTimeout(close, 120),
        onkeydown: (e) => {
            if (e.key === 'ArrowDown' && items.length) { e.preventDefault(); at = (at + 1) % items.length; draw(); }
            else if (e.key === 'ArrowUp' && items.length) { e.preventDefault(); at = at <= 0 ? items.length - 1 : at - 1; draw(); }
            else if (e.key === 'Enter') { e.preventDefault(); take(at >= 0 ? items[at].tag : ''); }
            else if (e.key === 'Tab' && at >= 0) { e.preventDefault(); input.value = before() + items[at].tag; close(); }
            else if (e.key === 'Escape' && items.length) { e.stopPropagation(); close(); }
        } });
    return { box: h('div', { class: 'tag-input' }, input, list), input, take: () => take(at >= 0 ? items[at].tag : '') };
}

// The dataset hint (stored as known_facts): one line true of every image, sent with every tag check and caption.
// The same setting is shown in Pantry, Label Maker and Candy Factory; editing it in one place changes it everywhere.
function datasetHintBox({ disabled = false, onsave = null } = {}) {
    const s = App.dataset.settings || {};
    const status = h('span', null, 'Sent with every tag check and every caption. Saved when you click away.');
    const area = keepSaved(h('textarea', { rows: 2, value: s.known_facts || '', disabled, 'aria-label': 'Dataset hint, true of every image',
        placeholder: 'Every image shows Senko, a fox girl with blonde hair, fox ears and a large fox tail.' }), (text) => act(null, async () => {
        const saved = (await api('/api/dataset/settings', 'PUT', { known_facts: text.trim() })).settings;
        App.dataset.settings = saved;
        status.textContent = saved.known_facts ? 'Saved. Tag checks and captions made before are now out of date.' : 'Cleared. Tag checks and captions made before are now out of date.';
        if (onsave) onsave(saved.known_facts);
    }));
    return field('Dataset hint', area, { plain: 'true of every image, for the tags and the captions', help: status });
}

// --- Tabs ---
// What each tab is for, in one line, shown under the tab bar.
const TAB_INTROS = {
    connect: ['Step 1.', ' Point the app at your model server and pick the models. Images only ever go to the server you name here.'],
    dataset: ['Step 2.', ' Open your folder of images. Fix what the Freshness Check finds, and give a hint to any image the model is likely to misread.'],
    style: ['Optional, for style datasets.', ' Find the images that do not belong with the rest, and the images or captions that are too alike.'],
    labels: ['Step 3.', ' Tag the images, let the model check each list, then review them all: write tag notes where it went wrong and send them together. No tag file changes on this tab.'],
    bench: ['Step 4.', ' Test caption recipes or the tag check side by side on the same images, or see the tagger at other thresholds, then export the test for scoring. Nothing on this tab is written to your dataset.'],
    run: ['Step 5.', ' Run the whole folder step after step: the tag check, then your review in Label Maker, then the captions, then the caption check. Captions are kept in the app until you save them to the files in step 8.'],
    review: ['Step 6, optional.', ' Every caption as a plain paragraph, the ones worth a look first: flagged, failed, cut off or out of date. An edit goes straight into the caption file.'],
    recipes: ['The prompts.', ' Each recipe is one version of the prompts and thinking. Write one here, then test it against the others in Taste Test (Test bench).'],
};

function showTab(name) {
    App.tab = name;
    const intro = TAB_INTROS[name];
    $('#tabIntro').replaceChildren(...(intro ? [h('b', null, intro[0]), intro[1]] : []));
    $$('.tab').forEach((tab) => tab.classList.toggle('active', tab.dataset.tab === name));
    $$('.panel').forEach((panel) => panel.classList.toggle('active', panel.id === `panel-${name}`));
    localStorage.setItem('tab', name);
    if (App.tabs[name] && App.tabs[name].show) App.tabs[name].show();
}

// The friendly "nothing here yet" panel for tabs that need a dataset.
function needsDataset(panel) {
    if (App.dataset.open) return false;
    panel.replaceChildren(h('div', { class: 'empty' },
        'The jar is empty. Point me at a folder of images.',
        h('div', null, h('button', { onclick: () => showTab('dataset') }, 'Open the Pantry'))));
    return true;
}

function refreshHeader() {
    const s = App.settings || {};
    const taster = s.verifier_model && s.verifier_model !== s.model ? ` · Taste Tester: ${s.verifier_model}` : '';
    $('#modelPillText').textContent = s.model ? `Captioner: ${s.model}${taster}` : 'no model chosen';
    $('#modelDot').classList.toggle('on', Boolean(s.model && App.caps.tested));
    $('#modelPill').title = s.model ? (App.caps.tested ? 'Connection tested' : 'Not tested yet. Open the Candy Shop tab') : 'Open the Candy Shop tab';
    const d = App.dataset;
    $('#datasetPill').textContent = d.open ? `📁 ${d.folder.split(/[\\/]/).pop()} · ${d.images.length} images` : '📁 no dataset open';
    if (d.open) $('#datasetPill').title = d.folder;
}

// --- Themes (candy is the default; the button switches to midnight and back) ---
const THEMES = ['candy', 'dark'];
const THEME_ICONS = { dark: '🌙', candy: '🍬' };
const THEME_NAMES = { dark: 'Midnight (blue)', candy: 'Candy (plum)' };
function setTheme(theme) {
    if (!THEMES.includes(theme)) theme = 'candy';
    document.documentElement.setAttribute('data-theme', theme);
    $('#themeToggle').textContent = THEME_ICONS[theme];
    $('#themeToggle').title = `Theme: ${THEME_NAMES[theme]}. Click to switch.`;
    localStorage.setItem('theme', theme);
}

// --- The finish sound: a handful of gumdrops dropping into a jar ---
// Made with the browser's own tone generator, so there is no sound file to ship.
let audio = null;
const soundOn = () => localStorage.getItem('sound') !== 'off';
const soundVolume = () => { const v = parseFloat(localStorage.getItem('volume')); return Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0.6; };
function wakeAudio() {
    try {
        audio = audio || new (window.AudioContext || window.webkitAudioContext)();
        if (audio.state === 'suspended') audio.resume();
    } catch (err) { audio = null; }
}
// Browsers only allow sound after a click, so the generator is woken on the first one.
document.addEventListener('pointerdown', wakeAudio, { once: true });

function playGumdrops(force = false) {
    if (!soundOn() && !force) return;
    wakeAudio();
    if (!audio) return;
    const start = audio.currentTime + 0.03;
    const loudness = soundVolume() / 0.6;   // 0.6 is the level the drops were tuned at
    if (loudness <= 0) return;
    // Each drop is a short tone that falls in pitch (the "plop"), then a quieter bounce.
    const drops = [[0.00, 880], [0.14, 700], [0.25, 990], [0.41, 620], [0.52, 830], [0.72, 560]];
    for (const [at, pitch] of drops) {
        for (const [delay, level, scale] of [[0, 0.22, 1], [0.085, 0.07, 0.8]]) {
            const tone = audio.createOscillator(), volume = audio.createGain();
            const t = start + at + delay;
            tone.type = 'sine';
            tone.frequency.setValueAtTime(pitch * scale * 1.3, t);
            tone.frequency.exponentialRampToValueAtTime(pitch * scale * 0.55, t + 0.1);
            volume.gain.setValueAtTime(0.0001, t);
            volume.gain.exponentialRampToValueAtTime(Math.max(0.0002, level * loudness), t + 0.008);
            volume.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
            tone.connect(volume).connect(audio.destination);
            tone.start(t);
            tone.stop(t + 0.18);
        }
    }
}

function setSound(on) {
    localStorage.setItem('sound', on ? 'on' : 'off');
    const button = $('#soundToggle');
    if (App.tab === 'connect' && App.tabs.connect) App.tabs.connect.show();
    button.textContent = on ? '🔔' : '🔕';
    button.title = on ? 'Finish sound is on (gumdrops when a test or batch finishes). Click to turn it off.' : 'Finish sound is off. Click to turn it on.';
}

// --- Live events ---
// The app sends progress as it happens, and a ping every few seconds when there is nothing else to say.
const eventHandlers = {};
function on(type, fn) { (eventHandlers[type] = eventHandlers[type] || []).push(fn); }
function dispatch(event) {
    for (const fn of eventHandlers[event.type] || []) {
        try { fn(event); } catch (err) { console.error(err); }       // one tab's mistake never stops the others
    }
}
App.lastEvent = 0;
App.polling = false;
function connectEvents() {
    const source = new EventSource('/api/events');
    source.onmessage = (message) => {
        App.lastEvent = Date.now();
        App.polling = false;
        dispatch(JSON.parse(message.data));
    };
}

// While a job runs, the page asks for its progress itself whenever the live updates have gone quiet, and
// hands the answer to the same handlers. Some security software holds back the live stream from this app;
// then the progress still moves, every two seconds, and the end of the job is still noticed.
// `read` turns what `url` returns into the events to hand on.
const watchers = new Map();
function watchJob(name, url, read) {
    if (watchers.has(name)) return;
    let busy = false;
    const timer = setInterval(async () => {
        if (busy || Date.now() - App.lastEvent < 4500) return;
        busy = true;
        try {
            const events = read(await api(url));
            App.polling = true;
            events.forEach(dispatch);
            if (events.every((event) => event.state !== 'running')) stop();
        } catch (err) { /* the app may be busy or restarting; try again in two seconds */ }
        finally { busy = false; }
    }, 2000);
    const stop = () => { clearInterval(timer); watchers.delete(name); };
    watchers.set(name, stop);
}

// A line for a live view when its progress comes from asking rather than from live updates.
const pollingNote = () => (App.polling ? h('p', { class: 't-meta', style: 'margin-top:8px' },
    'Live updates are not reaching this page, so it checks every 2 seconds. Some security software holds them back.') : null);


// --- Rock-candy crust, from Candy Echo: a deterministic crystal field drawn once as inline SVG,
// then revealed left to right by growing the clip window. ---
function mulberry32(a) {
    return function () {
        a |= 0; a = a + 0x6D2B79F5 | 0;
        let t = Math.imul(a ^ a >>> 15, 1 | a);
        t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
        return ((t ^ t >>> 14) >>> 0) / 4294967296;
    };
}
const _cClamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const _cLerp = (a, b, t) => a + (b - a) * t;
// Color flows along the stick: bubblegum pink -> orchid -> grape.
const _CRUST_STOPS = [[0, [255, 99, 176]], [0.5, [201, 92, 238]], [1, [167, 89, 245]]];
function _colorAt(t) {
    t = _cClamp(t, 0, 1);
    for (let i = 1; i < _CRUST_STOPS.length; i++) {
        if (t <= _CRUST_STOPS[i][0]) {
            const [t0, c0] = _CRUST_STOPS[i - 1], [t1, c1] = _CRUST_STOPS[i];
            const k = (t - t0) / (t1 - t0);
            return [_cLerp(c0[0], c1[0], k), _cLerp(c0[1], c1[1], k), _cLerp(c0[2], c1[2], k)];
        }
    }
    return _CRUST_STOPS[_CRUST_STOPS.length - 1][1];
}
const _cRgba = (c, a) => 'rgba(' + (c[0] | 0) + ',' + (c[1] | 0) + ',' + (c[2] | 0) + ',' + a + ')';
const _cShade = (c, f) => [_cClamp(c[0] * f, 0, 255), _cClamp(c[1] * f, 0, 255), _cClamp(c[2] * f, 0, 255)];
const _cMix = (c, d, t) => [_cLerp(c[0], d[0], t), _cLerp(c[1], d[1], t), _cLerp(c[2], d[2], t)];

// One faceted quartz-like crystal: body + lit facet + shadow facet + tip glint.
function _crystal(cx, cy, size, rot, base, rng) {
    const w = size * (0.46 + 0.34 * rng()), h = size * (1.05 + 0.75 * rng());
    const jg = (rng() - 0.5) * 0.18;
    const bottom = [w * 0.10 * jg, h / 2];
    const P = [[0, -h / 2], [w / 2, -h * 0.20], [w * 0.40, h * 0.30], bottom, [-w * 0.40, h * 0.28], [-w / 2, -h * 0.18]];
    const fmt = (p) => p[0].toFixed(1) + ',' + p[1].toFixed(1);
    const body = P.map(fmt).join(' ');
    const litFace = [P[0], P[5], P[4], bottom].map(fmt).join(' ');
    const shFace = [P[0], P[1], P[2], bottom].map(fmt).join(' ');
    const lit = _cShade(base, 1.28), dk = _cShade(base, 0.72);
    let g = '<g transform="translate(' + cx.toFixed(1) + ',' + cy.toFixed(1) + ') rotate(' + rot.toFixed(1) + ')">';
    g += '<polygon points="' + body + '" fill="' + _cRgba(base, 0.60) + '" stroke="' + _cRgba(_cShade(base, 1.5), 0.7) + '" stroke-width="0.5"/>';
    g += '<polygon points="' + litFace + '" fill="' + _cRgba(lit, 0.55) + '"/>';
    g += '<polygon points="' + shFace + '" fill="' + _cRgba(dk, 0.5) + '"/>';
    if (rng() > 0.45) {
        const gl = (w * 0.16).toFixed(1);
        g += '<polygon points="0,' + (-h / 2).toFixed(1) + ' ' + gl + ',' + (-h * 0.24).toFixed(1) + ' ' + (-gl) + ',' + (-h * 0.24).toFixed(1) + '" fill="rgba(255,255,255,0.75)"/>';
    }
    return g + '</g>';
}

// The rock-candy progress bar, from Candy Echo (style guide: kept for Candy Factory, where a whole batch runs).
// `fraction` is 0 to 1. The candy is drawn once the bar knows its width, and kept for that width.
const crustCache = new Map();
function rockCandy(fraction) {
    const percent = Math.max(0, Math.min(100, (fraction || 0) * 100));
    const reveal = h('div', { class: 'gen-reveal', style: `width:${percent}%` });
    const track = h('div', { class: 'gen-track', role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': Math.round(percent) }, reveal);
    requestAnimationFrame(() => {
        const width = Math.round(track.clientWidth);
        if (!width) return;
        if (!crustCache.has(width)) crustCache.set(width, buildCrustSVG(width, 42));
        reveal.innerHTML = crustCache.get(width);
    });
    return track;
}

function buildCrustSVG(W, H) {
    const rng = mulberry32(0x1F5A2C);       // fixed seed -> stable crust for a given width
    const cy = H / 2, stickH = 5;
    let s = '<svg class="gen-crust" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + W + ' ' + H
        + '" preserveAspectRatio="none" style="width:' + W + 'px;height:100%">'
        + '<defs>'
        + '<linearGradient id="genCore" x1="0" x2="1"><stop offset="0" stop-color="#ff63b0"/>'
        + '<stop offset="0.5" stop-color="#c95cee"/><stop offset="1" stop-color="#a759f5"/></linearGradient>'
        + '<filter id="genSoft" x="-20%" y="-60%" width="140%" height="220%"><feGaussianBlur stdDeviation="2.6"/></filter>'
        + '</defs>';
    // Coated spine (a soft glow copy + the solid core) spanning the full stick;
    // the outer clip window decides how much of it shows.
    s += '<rect x="0" y="' + (cy - 8) + '" width="' + W + '" height="16" rx="8" fill="url(#genCore)" opacity="0.4" filter="url(#genSoft)"/>';
    s += '<rect x="0" y="' + (cy - stickH / 2) + '" width="' + W + '" height="' + stickH + '" rx="' + (stickH / 2) + '" fill="url(#genCore)"/>';

    // Dense crystal field across the whole stick; small grains first, big last.
    const crystals = [];
    const STEP = 6.2;
    for (let x = 2; x <= W; x += STEP) {
        const per = 2 + Math.floor(rng() * 2);
        for (let k = 0; k < per; k++) {
            const cxj = x + (rng() - 0.5) * STEP * 1.7;
            const size = 3 + Math.pow(rng(), 1.9) * 12;
            const spread = 3 + (size / 15) * 7 + rng() * 5;
            const cyj = cy + (rng() < 0.5 ? -1 : 1) * rng() * spread;
            const rot = (rng() - 0.5) * 80;
            let base = _colorAt(cxj / W);
            base = _cShade(base, 0.82 + rng() * 0.4);
            if (rng() < 0.10) base = _cMix(base, [235, 255, 248], 0.55);  // occasional white sparkle grain
            crystals.push({ x: cxj, y: cyj, size, rot, base });
        }
    }
    crystals.sort((a, b) => a.size - b.size);
    for (const c of crystals) s += _crystal(c.x, c.y, c.size, c.rot, c.base, rng);

    // Larger turquoise milestone gem at every 5% mark, on top with a soft glow.
    const TURQ = [64, 224, 208];
    for (let i = 1; i <= 20; i++) {
        const px = W * (i * 5) / 100;
        const mr = mulberry32(0x7EA1 + i * 997);
        const size = 18 + mr() * 4;          // a little bigger than the crust crystals
        const rot = (mr() - 0.5) * 34;
        const y = cy - 2 - mr() * 3;
        s += '<ellipse cx="' + px.toFixed(1) + '" cy="' + cy + '" rx="' + (size * 0.72).toFixed(1) + '" ry="' + (size * 0.85).toFixed(1) + '" fill="rgba(64,224,208,0.30)" filter="url(#genSoft)"/>';
        s += _crystal(px, y, size, rot, TURQ, mr);
    }
    return s + '</svg>';
}
