// Sorting Table (Review), build piece 6: every caption as a plain paragraph, the ones worth a look first. Code
// points at what it can: flagged sentences, failed or cut-off captions, out-of-date ones, and images without a
// hint. An edit here goes straight into picture_nl.txt, with the old text kept in the image's history.
// Sweet Talk (the review chat) talks about one caption at a time; nothing changes until you use its caption.

(function () {
    const panel = $('#panel-review');
    let page = null;                                  // what /api/sorting returned
    let order = localStorage.getItem('sortingOrder') === 'name' ? 'name' : 'look';
    let showing = ['look', 'flagged', 'failed', 'stale', 'nohint', 'all'].includes(localStorage.getItem('sortingShow')) ? localStorage.getItem('sortingShow') : 'look';
    let query = '';
    const editing = new Map();                        // image id -> the text being edited
    const rewriting = new Set();                      // images sent to Candy Factory to be written again
    let listSlot = null, sideSlot = null;
    const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

    async function load() {
        page = await api(`/api/sorting?order=${order}`);
        setCount(page.counts.to_look);
    }

    function setCount(n) {
        const badge = $('#reviewCount');
        badge.hidden = !n;
        badge.textContent = n;
        badge.title = `${plural(n, 'caption')} worth a look, not looked at yet`;
    }

    const FILTERS = {
        look: ['Worth a look', (r) => !r.looked && r.reasons.some((x) => x !== 'no hint')],
        apples: ['Bad apples', (r) => r.reasons.includes('bad apple')],
        flagged: ['Code flags', (r) => r.reasons.includes('flagged')],
        failed: ['Failed or cut off', (r) => r.reasons.includes('failed') || r.reasons.includes('cut off')],
        stale: ['Out of date', (r) => r.reasons.includes('out of date')],
        nohint: ['No hint', (r) => r.reasons.includes('no hint')],
        all: ['All', () => true],
    };
    const same = (text) => String(text).toLowerCase();
    const found = (r) => !query || same(r.rel).includes(query) || same(r.text).includes(query);

    // ---- The left column: what to look at ----------------------------------------------------------

    function sideCard() {
        const c = page.counts;
        const n = (key) => page.rows.filter(FILTERS[key][1]).length;
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'What to look at', h('span', { class: 't-plain' }, 'optional'))),
            h('p', { class: 't-help' }, `${plural(c.all, 'caption')}. With a hint and the reviewed tags, most need no review. Code points at the ones worth a look:`),
            h('div', { class: 'stack', style: 'margin:12px 0' },
                Object.entries(FILTERS).map(([key, [label]]) => choice('radio', `${label} (${n(key)})`, {
                    name: 'sortingShow', value: key, checked: showing === key,
                    help: { look: 'A bad apple, flagged, failed, cut off or out of date, and not marked as looked at.', apples: 'The caption check (Bad Apples, step 7 in Candy Factory) put a high flag on these: a color, a crop, a gaze, a count or a thing the image does not show.', flagged: 'A sentence with a banned word, a hedge, a body part\'s own left or right, or a slip in form (a raw tag, a rating code, a line break, a double space).',
                        nohint: 'The model had no hint for these. In the hand tests they did worse.' }[key] || null,
                    onchange: () => { showing = key; localStorage.setItem('sortingShow', key); drawList(); } }))),
            field('Order', segmented([['look', 'Worth a look first'], ['name', 'By name']], order, (value) => act(null, async () => {
                order = value; localStorage.setItem('sortingOrder', value); await load(); drawList();
            }), { label: 'Order' })),
            field('Find', h('input', { type: 'search', value: query, placeholder: 'a file name or words in a caption', 'aria-label': 'Find captions',
                oninput: debounce((e) => { query = same(e.target.value.trim()); drawList(); }, 150) })),
            h('p', { class: 't-help', style: 'margin-top:12px' }, `${plural(c.looked, 'caption')} marked as looked at. Code checks: banned words (this dataset's Leave-Out Jars${page.banned.length ? '' : ', none ticked'}), hedges, a body part's own left or right, and slips in form (a raw tag, a rating code, a line break, a double space). They only flag.`),
            h('p', { class: 't-help', style: 'margin-top:8px' }, h('b', null, 'Sweet Talk'), ' (the review chat): tell the model what is wrong with one caption, and it answers with the caption changed only there. Nothing is saved until you use it.'));
    }

    // ---- The right column: the captions -------------------------------------------------------------

    const REASON_CHIPS = { 'bad apple': ['bad', 'bad apple'], flagged: ['warn', 'flagged'], failed: ['bad', 'failed'], 'cut off': ['warn', 'cut off'], 'out of date': ['warn', 'out of date'], 'no hint': ['info', 'no hint'] };

    function chips(r) {
        const out = r.reasons.map((reason) => chip(...REASON_CHIPS[reason], reason === 'out of date' ? { title: `Since it was written, ${r.stale}.` } : {}));
        if (r.looked) out.push(chip('ok', 'looked at'));
        if (r.edited) out.push(tag('edited by you', { title: 'The model\'s own caption is kept under History.' }));
        if (r.where === 'app') out.push(chip('info', 'not saved yet', { title: 'Only in the app. Save it in Candy Factory (Run), step 8.' }));
        if (r.file_differs) out.push(chip('info', 'file differs', { title: 'Its picture_nl.txt holds other text than the run wrote. The file is shown.' }));
        if (rewriting.has(r.id)) out.push(chip('info', 'being written again'));
        if (r.text) out.push(tag(`${r.words} words`));
        return out;
    }

    function captionBody(r) {
        if (editing.has(r.id)) {
            const area = h('textarea', { rows: 6, value: editing.get(r.id), 'aria-label': `Caption of ${r.rel}`, 'data-focus': `edit-${r.id}`,
                oninput: (e) => editing.set(r.id, e.target.value) });
            setTimeout(() => area.focus(), 0);
            return h('div', { class: 'sorting-edit' }, area,
                h('div', { class: 'row', style: 'margin-top:8px' },
                    h('button', { onclick: (e) => act(e.target, async () => {
                        const updated = await api(`/api/sorting/${r.id}/caption`, 'PUT', { text: editing.get(r.id) });
                        editing.delete(r.id);
                        replaceRow(updated);
                        toast(`Saved into ${r.rel.replace(/\.[^.]+$/, '')}_nl.txt. The old text is in its history.`);
                    }) }, 'Save the caption'),
                    h('button', { class: 'quiet', onclick: () => { editing.delete(r.id); redraw(r.id); } }, 'Cancel'),
                    h('span', { class: 't-meta' }, 'Saved straight into the caption file.')));
        }
        if (!r.text) return notice('error', 'No caption.', r.error || 'Writing it failed.');
        return h('p', { class: 'sorting-text' }, markFlags(r.text, r.flags, r.critique && !r.critique.stale ? r.critique.flags : null));
    }

    function captionRow(r) {
        return h('div', { class: 'sorting-row', 'data-id': r.id },
            h('img', { src: thumbUrl(r.id), loading: 'lazy', alt: r.rel, title: 'Click to see the image, and its hint', onclick: () => openImage(r) }),
            h('div', { style: 'min-width:0' },
                h('div', { class: 'spread' }, h('b', { class: 'factory-name' }, r.rel), h('span', { class: 'chips' }, chips(r))),
                captionBody(r),
                r.flag_line ? h('p', { class: 't-help' }, chip('warn', 'code checks'), ' ', r.flag_line, '. Flags only.') : null,
                r.text && r.error && !r.edited ? notice('warn', r.error) : null,
                // Clicking a quote opens the editor with those words selected, ready to be typed over.
                appleBlock(r.critique, { onfind: (quote) => {
                    if (!editing.has(r.id)) editing.set(r.id, r.text);
                    redraw(r.id);
                    setTimeout(() => {
                        const area = $(`[data-focus="edit-${r.id}"]`, panel), spot = area && findQuote(area.value, quote);
                        if (area && spot) { area.focus(); area.setSelectionRange(spot[0], spot[1]); }
                    }, 30);
                } }),
                h('p', { class: 't-help' }, h('b', null, 'Hint: '), r.hint || h('span', { class: 'muted' }, 'none'), ' ',
                    h('a', { href: '#', onclick: (e) => { e.preventDefault(); openImage(r); } }, r.hint ? 'Change' : 'Add one')),
                h('details', { class: 'sorting-more', keep: `sorting-more-${r.id}` }, h('summary', { class: 't-meta' }, `Tags sent (${r.tags_from})${r.recipe ? ` · ${r.recipe}` : ''}`),
                    h('p', { class: 't-help' }, r.tags || 'none')),
                editing.has(r.id) ? null : h('div', { class: 'row sorting-actions' },
                    h('button', { class: r.looked ? 'quiet small' : 'small', onclick: (e) => act(e.target, async () => {
                        replaceRow(await api(`/api/sorting/${r.id}/looked`, 'POST', { looked: !r.looked }));
                        refreshCount();
                    }) }, r.looked ? 'Not looked at' : 'Looks right'),
                    r.text ? h('button', { class: 'quiet small', onclick: () => { editing.set(r.id, r.text); redraw(r.id); } }, 'Edit') : null,
                    r.text ? h('button', { class: 'quiet small', onclick: () => sweetTalk(r) }, 'Sweet Talk') : null,
                    h('button', { class: 'quiet small', disabled: rewriting.has(r.id), title: 'Write this caption again in Candy Factory (Run), with the image\'s tags and hint as they are now. The text here stays until it is saved.',
                        onclick: (e) => act(e.target, async () => {
                            if (r.edited && !confirm('You edited this caption. Writing it again makes a new one in the app; your edit stays in the file until you save from Candy Factory. Go on?')) return;
                            await api('/api/factory/start', 'POST', { ids: [r.id] });
                            rewriting.add(r.id);
                            watchJob('factory', '/api/factory/status', (status) => [{ type: 'factory_progress', ...status.job, state: status.job.state === 'paused' ? 'running' : status.job.state, real: status.job.state }]);
                            redraw(r.id);
                            toast('Writing it again in Candy Factory (Run).');
                        }) }, 'Write it again'),
                    h('button', { class: 'ghost small', onclick: () => showHistory(r) }, 'History'),
                    r.from_run ? h('button', { class: 'ghost small', onclick: () => showRequest(r) }, 'Request') : null)));
    }

    // ---- Sweet Talk (the review chat): one caption, one image, kept only while the window is open ------------

    function changesView(changes) {
        return changes.map((c) => [
            c.kind === 'same' ? h('span', null, c.new) : null,
            c.kind === 'changed' ? [h('del', null, c.old), ' ', h('ins', null, c.new)] : null,
            c.kind === 'added' ? h('ins', null, c.new) : null,
            c.kind === 'removed' ? h('del', null, c.old) : null, ' ']);
    }

    function sweetTalk(r) {
        const turns = [];                              // { says, reply, changes, flags, error, seconds, thought }
        let busyNow = false, close = () => {};
        const log = h('div', { class: 'talk-log', role: 'log', 'aria-live': 'polite' });
        const input = h('textarea', { rows: 3, placeholder: 'What is wrong, in plain words: she is a mermaid, that is her tail, not legs',
            'aria-label': 'What is wrong with the caption', onkeydown: (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(); } });
        const sendButton = h('button', { onclick: () => send() }, 'Send');
        const thinking = toggle('Let the model think', { checked: !!page.sweet_talk_thinking,
            onchange: (e) => act(null, async () => { page.sweet_talk_thinking = (await api('/api/sweettalk/settings', 'PUT', { thinking: e.target.checked })).thinking; }) });

        function drawLog() {
            log.replaceChildren(turns.map((t, n) => {
                const last = n === turns.length - 1;
                return h('div', { class: 'talk-turn' },
                    h('div', { class: 'talk-you' }, h('b', null, 'You: '), t.says),
                    t.pending ? h('div', { class: 'talk-model t-meta' }, 'Writing…')
                        : t.error && !t.reply ? notice('error', 'No caption came back.', t.error)
                            : h('div', { class: 'talk-model' },
                                h('div', { class: 't-meta' }, `The model's caption${t.changes.some((c) => c.kind !== 'same') ? ', with what changed marked' : ': nothing changed'} · ${t.seconds} s${t.thought ? ' · it thought' : ''}`),
                                h('p', { class: 'talk-caption' }, changesView(t.changes)),
                                t.error ? notice('warn', t.error) : null,
                                t.flags.length ? h('p', { class: 't-help' }, chip('warn', 'code checks'), ' ', t.flags.map((f) => `"${f.sentence}"`).join(' ')) : null,
                                last ? h('div', { class: 'row', style: 'margin-top:8px' },
                                    h('button', { onclick: (e) => act(e.target, async () => {
                                        const updated = await api(`/api/sorting/${r.id}/caption`, 'PUT', { text: t.reply, from: 'sweet talk' });
                                        replaceRow(updated);
                                        toast(`Saved into the caption file. The old text is in its history.`);
                                        close();
                                    }) }, 'Use this caption'),
                                    h('button', { class: 'quiet', title: 'Adds what you said to this image\'s hint, so a later "Write it again" knows it too. Changing the hint marks its tag check and caption out of date.',
                                        onclick: (e) => act(e.target, async () => {
                                            const words = turns.map((x) => x.says.trim().replace(/[.\s]*$/, '.')).join(' ');
                                            const hint = [r.hint, words].filter(Boolean).join(' ');
                                            const saved = (await api(`/api/image/${r.id}/note`, 'PUT', { text: hint })).note;
                                            r.hint = saved;
                                            toast('Added to the hint.');
                                        }) }, 'Add my words to the hint')) : null));
            }));
            log.scrollTop = log.scrollHeight;
        }

        async function send() {
            const says = input.value.trim();
            if (!says || busyNow) return;
            busyNow = true;
            sendButton.disabled = true;
            const earlier = turns.filter((t) => t.reply).map((t) => ({ says: t.says, reply: t.reply }));
            const turn = { says, pending: true };
            turns.push(turn);
            input.value = '';
            drawLog();
            try {
                const d = await api(`/api/sweettalk/${r.id}`, 'POST', { turns: earlier, says });
                Object.assign(turn, { pending: false, reply: d.reply, changes: d.changes, flags: d.flags, error: d.error, seconds: d.seconds, thought: d.thought });
            } catch (err) {
                turns.pop();
                input.value = says;
                toast(err.message, true);
            } finally {
                busyNow = false;
                sendButton.disabled = false;
                drawLog();
                input.focus();
            }
        }

        close = overlay(h('div', { class: 'modal talk' },
            h('div', { class: 'spread' }, h('h2', null, 'Sweet Talk', h('span', { class: 't-plain' }, `the review chat · ${r.rel}`)),
                h('button', { class: 'quiet small', onclick: () => close() }, 'Close')),
            h('div', { class: 'talk-top' },
                h('img', { src: thumbUrl(r.id), alt: r.rel, onclick: () => viewImage(r.id, r.rel) }),
                h('div', null, h('div', { class: 't-meta' }, 'The caption now'), h('p', { class: 'talk-caption' }, markFlags(r.text, r.flags, r.critique && !r.critique.stale ? r.critique.flags : null)))),
            r.critique && !r.critique.stale && r.critique.flags.length ? h('p', { class: 't-help', style: 'margin-bottom:8px' }, `The model is told what the caption check found (${plural(r.critique.flags.length, 'thing')}), as possible mistakes to check against the image. You can just say "fix what the check found".`) : null,
            log,
            field('What is wrong', input, { help: 'The model changes only what your words call for. Ctrl+Enter sends. This chat is about this one image, and it is gone when you close it.' }),
            h('div', { class: 'row' }, sendButton, thinking)), { center: true });
        setTimeout(() => input.focus(), 0);
    }

    function openImage(r) {
        viewImage(r.id, r.rel, [], { value: r.hint, onsave: () => act(null, async () => { await load(); drawList(); }) });
    }

    function showHistory(r) {
        act(null, async () => {
            const d = await api(`/api/sorting/${r.id}/history`);
            const model = r.model_caption ? [h('h3', null, 'The model\'s own caption'), h('p', { class: 'payload' }, r.model_caption)] : null;
            overlay(h('div', { class: 'modal' },
                h('h2', null, 'Caption history: ', r.rel),
                h('p', { class: 'hint', style: 'margin:6px 0 12px' }, 'Earlier text of this image\'s caption file, newest first. Copy what you want back into Edit.'),
                model,
                d.history.length ? d.history.map((one) => h('div', { style: 'margin-top:12px' },
                    h('div', { class: 't-meta' }, `${new Date(one.created * 1000).toLocaleString()} · replaced because ${one.reason}`),
                    h('p', { class: 'payload' }, one.old))) : h('p', { class: 't-help' }, 'No earlier versions.')), { center: true });
        });
    }

    function showRequest(r) {
        act(null, async () => {
            const d = await api(`/api/factory/${r.id}/request`);
            const system = (((d.request || {}).messages || []).find((m) => m.role === 'system') || {}).content || '(none)';
            overlay(h('div', { class: 'modal' },
                h('h2', null, 'Exact request: ', r.rel),
                h('p', { class: 'hint', style: 'margin:6px 0 12px' }, `Recipe "${(d.recipe || {}).name}", ${d.model}. One image and the text below.`),
                h('h3', null, 'The message sent with the image'), h('pre', { class: 'payload' }, d.message || ''),
                d.thinking ? [h('h3', { style: 'margin-top:12px' }, 'The model\'s thinking'), h('pre', { class: 'payload' }, d.thinking)] : null,
                h('h3', { style: 'margin-top:12px' }, 'System prompt'), h('pre', { class: 'payload' }, system)), { center: true });
        });
    }

    function replaceRow(updated) {
        const at = page.rows.findIndex((r) => r.id === updated.id);
        if (at >= 0) page.rows[at] = updated;
        redraw(updated.id);
        if (sideSlot) sideSlot.replaceChildren(sideCard());
    }

    function redraw(id) {
        const old = listSlot && $(`.sorting-row[data-id="${id}"]`, listSlot);
        const r = page.rows.find((x) => x.id === id);
        if (old && r) old.replaceWith(captionRow(r));
    }

    function drawList() {
        if (!listSlot) return;
        const rows = page.rows.filter(FILTERS[showing][1]).filter(found);
        listSlot.replaceChildren(rows.length ? rows.map(captionRow)
            : h('p', { class: 't-help' }, page.rows.length ? (showing === 'look' ? 'Nothing is pointed at. Every flagged, failed or out-of-date caption is looked at, or there are none.' : 'None here.')
                : 'No captions yet. Write them in Candy Factory (Run).'));
        if (sideSlot) sideSlot.replaceChildren(sideCard());
    }

    function render() {
        sideSlot = h('div', null, sideCard());
        listSlot = h('div', { class: 'sorting-list' });
        panel.replaceChildren(h('div', { class: 'cols side-left' }, sideSlot,
            h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', null, 'Captions', h('span', { class: 't-plain' }, 'as plain paragraphs'))), listSlot)));
        drawList();
    }

    function refreshCount() {
        if (!App.dataset.open) return;
        api('/api/sorting/count').then((d) => setCount(d.to_look)).catch(() => {});
    }

    // A caption written again in Candy Factory comes back here when the run ends.
    on('factory_progress', (event) => {
        const state = event.real || event.state;
        if (state === 'running' || state === 'paused') return;
        rewriting.clear();
        if (App.tab === 'review' && !editing.size) act(null, async () => { await load(); drawList(); });
        else refreshCount();
    });

    App.tabs.review = {
        show: () => act(null, async () => {
            if (!App.dataset.open) { needsDataset(panel); return; }
            await load();
            render();
        }),
        open: (id) => { showing = 'all'; query = ''; showTab('review'); setTimeout(() => { const el = $(`.sorting-row[data-id="${id}"]`, panel); if (el) el.scrollIntoView({ block: 'center' }); }, 400); },
        reset: () => { page = null; editing.clear(); rewriting.clear(); query = ''; setCount(0); },
        refreshCount,
    };
})();
