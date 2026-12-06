// Taste Test (Test bench): run recipes side by side on the same images, tags and seeds.
// One request writes each caption. Nothing here is written to the dataset folder, and nothing is scored:
// a finished test is exported as one file for you, or another model, to judge. The recipes themselves are
// written in Recipe Box (Prompts); its "Test in Taste Test" button ticks one here.

(function () {
    const panel = $('#panel-bench');
    let book = { recipes: [], sent: [], thinking_control: null };   // the recipes, and what this server is sent
    let page = { images: [], trials: [], job: { state: 'idle' } };
    let openTrial = null;       // id of the test whose results are shown
    let shownHints = null;      // 'with' or 'without', when a test ran both
    const picked = { arms: new Set(['writing-v2']), images: 'all', hints: 'without', tags: localStorage.getItem('tasteTags') === 'reviewed' ? 'reviewed' : 'files', seeds: '1, 2', limit: 600, label: '' };
    const live = new Map();     // the requests in flight, by their place in the test's order
    let lastDone = 0;

    const recipe = (id) => book.recipes.find((r) => r.id === id);
    const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
    const running = () => page.job && page.job.state === 'running';
    const watch = () => { if (running()) watchJob('trial', '/api/trials/status', (status) => [{ type: 'trial_progress', ...status }]); };

    async function load() {
        [book, page] = await Promise.all([api('/api/recipes'), api('/api/trials')]);
        for (const id of [...picked.arms]) if (!recipe(id)) picked.arms.delete(id);
        if (openTrial && !page.trials.some((t) => t.id === openTrial)) openTrial = null;
        if (!openTrial && page.trials.length) openTrial = page.trials[0].id;
    }

    // --- Images --------------------------------------------------------------

    const inTest = () => (picked.images === 'pins' ? page.images.filter((i) => i.pinned) : page.images);

    function imagesCard() {
        const set = inTest();
        const untagged = set.filter((i) => !i.tags).length, hinted = set.filter((i) => i.note).length;
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Sampler Box', h('span', { class: 't-plain' }, 'the images a test runs on'))),
            h('p', { class: 't-help' }, `${plural(set.length, 'image')} in this test: ${hinted} with a hint, ${set.length - untagged} with tags. Click a picture to write its hint; the star pins it.`),
            untagged ? notice('warn', `${plural(untagged, 'image')} ${untagged === 1 ? 'has' : 'have'} no tag file.`, 'Tag them in Label Maker (Tags), or the model gets no tags for them.') : null,
            h('div', { class: 'tiles taste-tiles' }, page.images.filter((image) => picked.images !== 'pins' || image.pinned).map((image) => h('div', { class: 'tile', title: image.rel,
                onclick: () => viewImage(image.id, image.rel, [], { value: image.note, onsave: (saved) => { image.note = saved; renderLeft(); } }) },
                h('img', { src: thumbUrl(image.id), loading: 'lazy', alt: image.rel }),
                h('button', { class: 'pin', 'aria-pressed': String(!!image.pinned), 'aria-label': image.pinned ? 'Unpin' : 'Pin to the Sampler Box', title: image.pinned ? 'Pinned: click to unpin' : 'Pin to the Sampler Box', onclick: (e) => {
                    e.stopPropagation();
                    act(null, async () => { await api('/api/test/pin', 'POST', { id: image.id, pinned: !image.pinned }); image.pinned = !image.pinned; renderLeft(); });
                } }, '★'),
                h('div', { class: 'name' }, image.rel),
                h('div', { class: 'chips' }, image.tags ? tag(`${image.tags} tags`) : chip('warn', 'no tags'), image.note ? chip('ok', 'hint', { title: image.note }) : null)))));
    }

    // --- Run -----------------------------------------------------------------

    function showRequest() {
        const first = inTest()[0], arm = [...picked.arms][0];
        if (!first || !arm) { toast('Pick at least one image and one recipe first.', true); return; }
        act(null, async () => {
            const data = await api('/api/trials/request', 'POST', { id: first.id, recipe: arm, hints: picked.hints !== 'without', tags: picked.tags });
            requestOverlay(`${recipe(arm).name}, ${first.rel}`, data.body, data.message);
        });
    }

    function requestOverlay(title, body, message) {
        const system = ((body.messages || []).find((m) => m.role === 'system') || {}).content || '(none)';
        overlay(h('div', { class: 'modal' },
            h('h2', null, 'Exact request: ', title),
            h('p', { class: 'hint', style: 'margin:6px 0 12px' }, 'This is everything the model is sent for this caption: one image and the text below. Nothing from any other image is in it.'),
            h('h3', null, 'The message sent with the image'), h('pre', { class: 'payload' }, message),
            h('h3', { style: 'margin-top:12px' }, 'System prompt'), h('pre', { class: 'payload' }, system),
            h('h3', { style: 'margin-top:12px' }, 'The whole request, as sent'), h('pre', { class: 'payload' }, JSON.stringify(body, null, 2))), { center: true });
    }

    function runCard() {
        const set = inTest();
        const modes = picked.hints === 'both' ? 2 : 1;
        const seeds = picked.seeds.split(/[\s,]+/).filter(Boolean);
        const total = picked.arms.size * set.length * seeds.length * modes;
        const pinned = page.images.filter((i) => i.pinned).length;
        const busy = running();
        const kindName = { style: 'Style', character: 'Character', concept: 'Concept' };
        const arms = book.recipes.filter((r) => r.step !== 'tags').map((r) => choice('checkbox', r.name, {
            checked: picked.arms.has(r.id), disabled: !!r.not_ready || busy, title: r.not_ready || r.about || '',
            help: r.not_ready ? 'Not ready yet: open it in Recipe Box (Prompts) to see why.'
                : [kindName[r.kind] ? `${kindName[r.kind]}${r.default ? ' default' : ''}` : null, r.thinking.caption ? 'thinking on' : 'thinking off'].filter(Boolean).join(' · '),
            onchange: (e) => { if (e.target.checked) picked.arms.add(r.id); else picked.arms.delete(r.id); renderLeft(); } }));
        const go = h('button', { disabled: busy || !total, onclick: (e) => act(e.target, async () => {
            live.clear();
            const started = await api('/api/trials/start', 'POST', { label: picked.label, arms: [...picked.arms], images: picked.images, hints: picked.hints, tags: picked.tags, seeds, limit: picked.limit });
            page = started;
            watch();
            openTrial = started.trial_id;
            shownHints = null;
            render();
        }) }, busy ? 'Running…' : `Run the test (${total} captions)`);
        const stop = busy ? h('button', { class: 'quiet', disabled: page.job.stopping, onclick: (e) => act(e.target, async () => { page = await api('/api/trials/stop', 'POST'); refreshLive(); e.target.textContent = 'Stopping after the captions in flight…'; }) },
            page.job.stopping ? 'Stopping after the captions in flight…' : 'Cancel') : null;
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Take a Bite', h('span', { class: 't-plain' }, 'run a test'))),
            field(h('span', null, 'Recipes to compare'), h('div', null, arms,
                h('button', { class: 'ghost small', onclick: () => showTab('recipes') }, 'Write or change recipes in Recipe Box (Prompts)')),
                { help: 'Each recipe is an arm. Every arm gets the same images, tags and seeds.' }),
            field('Images', segmented([['all', `Every image (${page.images.length})`], ['pins', `Pinned (${pinned})`]], picked.images, (value) => { picked.images = value; renderLeft(); }, { label: 'Images', disabled: busy })),
            field('Hints', segmented([['without', 'Without'], ['with', 'With'], ['both', 'Both']], picked.hints, (value) => { picked.hints = value; renderLeft(); }, { label: 'Hints', disabled: busy }),
                { help: 'Both runs every image without its hint first, then with it.' }),
            field('Tags', h('select', { disabled: busy, onchange: (e) => { picked.tags = e.target.value; localStorage.setItem('tasteTags', picked.tags); } },
                [['files', 'From the tag files'], ['reviewed', 'Reviewed in Label Maker (Tags)']].map(([value, label]) => h('option', { value, selected: picked.tags === value }, label))),
                { help: `${set.filter((i) => i.reviewed).length} of ${set.length} reviewed. An image that was not reviewed sends its tag file.` }),
            h('div', { class: 'fields' },
                field('Seeds', h('input', { type: 'text', value: picked.seeds, disabled: busy, onchange: (e) => { picked.seeds = e.target.value; renderLeft(); } }), { help: 'One caption per seed.' }),
                field('Time limit', h('div', { class: 'with-unit' }, h('input', { type: 'number', class: 'narrow', min: 30, max: 3600, value: picked.limit, disabled: busy, onchange: (e) => { picked.limit = Number(e.target.value) || 600; } }), h('span', null, 'seconds')),
                    { help: 'Longer is stopped and marked.' })),
            field('Name this test', h('input', { type: 'text', value: picked.label, disabled: busy, placeholder: 'such as "16 images, baseline against v2"', oninput: (e) => { picked.label = e.target.value; } })),
            h('p', { class: 't-meta' }, App.settings.model ? `Model: ${App.settings.model} · ${App.settings.requests_at_once || 4} at once` : 'No model chosen yet: pick one in Candy Shop (Connect).'),
            h('div', { class: 'card-foot' }, go, stop, h('button', { class: 'quiet', onclick: showRequest }, 'Exact request')));
    }

    // One small box per caption being written. The thinking box keeps its open or closed state between updates.
    const thinkingOpen = new Map();
    function flightBox(card) {
        const think = card.thinking ? h('details', { class: 'taste-think', open: thinkingOpen.has(card.order) ? thinkingOpen.get(card.order) : !card.text,
            ontoggle: (e) => thinkingOpen.set(card.order, e.target.open) },
            h('summary', null, 'Thinking', h('span', { class: 'plain' }, 'not part of the caption')), h('pre', null, card.thinking.slice(-1500))) : null;
        return h('div', { class: 'taste-flight well' },
            h('div', { class: 'hint', title: card.rel }, h('b', null, card.rel)),
            h('div', { class: 't-meta' }, `Seed ${card.seed} · ${card.hints ? 'with' : 'without'} hint · ${card.seconds || 0} s · ${card.arm}`),
            think,
            h('p', { class: 'taste-text' }, card.text || (card.thinking ? '' : 'Waiting for the first words…')));
    }

    function liveView() {
        const job = page.job || {};
        if (job.state !== 'running') {
            if (!job.message) return null;
            return notice(job.state === 'failed' ? 'error' : job.state === 'stopped' ? 'info' : 'ok', job.message);
        }
        const cards = [...live.values()].sort((a, b) => a.order - b.order);
        return h('div', { class: 'card', role: 'status' },
            h('div', { class: 'card-head' }, h('h2', null, 'Now running', h('span', { class: 't-plain' }, page.trials.length && page.trials[0].id === job.trial_id ? page.trials[0].label : ''))),
            h('div', { class: 'progress' },
                h('div', { class: 'progress-top' },
                    h('span', null, `${job.done} of ${job.total} captions done`, job.failed ? `, ${job.failed} failed` : ''),
                    h('span', { class: 't-meta' }, job.stopping ? 'Stopping: the captions in flight finish, no new one starts.'
                        : cards.length ? `${cards.length} being written now, up to ${job.at_once || 1} at once` : 'Getting ready…')),
                h('div', { class: 'progress-bar' }, h('i', { style: `width:${job.total ? (job.done / job.total) * 100 : 0}%` }))),
            h('div', { class: 'taste-flights' }, cards.map(flightBox)),
            pollingNote());
    }

    let liveSlot = null;
    function refreshLive() {
        if (liveSlot && liveSlot.isConnected) liveSlot.replaceChildren(liveView());
    }

    // The server's list of requests in flight is the truth; the words in each come from the text events.
    function syncFlights(list) {
        const now = new Set((list || []).map((card) => card.order));
        for (const order of [...live.keys()]) if (!now.has(order)) { live.delete(order); thinkingOpen.delete(order); }
        for (const card of list || []) live.set(card.order, { ...(live.get(card.order) || {}), ...card });
    }

    // --- Saved tests and results ----------------------------------------------

    function testsCard() {
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Test Batches', h('span', { class: 't-plain' }, 'every test run on this folder'))),
            page.trials.length ? h('div', { class: 'table-wrap' }, h('table', null,
                h('thead', null, h('tr', null, h('th', null, 'Test'), h('th', null, 'Recipes'), h('th', { class: 'num' }, 'Images'), h('th', null, 'Hints'), h('th', { class: 'num' }, 'Captions'), h('th'))),
                h('tbody', null, page.trials.map((t) => h('tr', { class: t.id === openTrial ? 'selected' : '', 'data-trial': t.id },
                    h('td', null, h('a', { href: '#', onclick: (e) => { e.preventDefault(); openTrial = t.id; shownHints = null; markOpenTest(); refreshResults(); } }, t.label),
                        h('div', { class: 't-meta' }, `${new Date(t.created * 1000).toLocaleString()} · ${t.model || 'model not recorded'}`)),
                    h('td', null, t.arms.join(' · ')),
                    h('td', { class: 'num' }, t.images),
                    h('td', null, t.hints),
                    h('td', { class: 'num' }, t.count, t.state === 'done' ? '' : h('div', { class: 't-meta' }, t.state)),
                    h('td', { class: 'actions' },
                        h('a', { href: `/api/trials/${t.id}/export`, title: 'One page to read, or to hand to another model for scoring' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                        h('a', { href: `/api/trials/${t.id}/export?format=json`, title: 'The same test with every request, for a script or a model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')),
                        h('button', { class: 'ghost small icon', title: 'Remove this test', 'aria-label': `Remove the test ${t.label}`, disabled: running() && page.job.trial_id === t.id, onclick: (e) => act(e.target, async () => {
                            if (!confirm(`Remove the test "${t.label}"? Nothing in the dataset folder changes.`)) return;
                            page = await api(`/api/trials/${t.id}`, 'DELETE');
                            if (openTrial === t.id) openTrial = page.trials.length ? page.trials[0].id : null;
                            render();
                        }) }, '✕')))))))
                : h('p', { class: 't-help' }, 'No tests yet. Each test is kept here with the exact recipes and model settings it ran with.'));
    }

    // The caption with each sentence the code checks flagged marked, and what tripped it on hover.
    const CHECK_NAMES = { banned: 'banned words', hedge: 'hedges', side: 'left or right' };
    function flagged(caption, flags) {
        const out = [];
        let at = 0;
        for (const flag of flags) {
            const start = caption.indexOf(flag.sentence, at);
            if (start < 0) continue;
            out.push(caption.slice(at, start));
            const why = flag.kinds.map((kind) => `${CHECK_NAMES[kind]}: ${flag.found[kind].join(', ')}`).join('; ');
            out.push(h('mark', { title: why }, flag.sentence));
            at = start + flag.sentence.length;
        }
        out.push(caption.slice(at));
        return out;
    }

    function resultCell(result, title) {
        const meta = [`seed ${result.seed}`, `${result.words} words`, `${result.seconds} s`, result.thought ? 'thinking seen' : 'no thinking seen'];
        return h('div', { class: 'taste-result' + (result.error && !result.caption ? ' failed' : '') },
            h('div', { class: 'spread' },
                h('span', { class: 't-meta' }, meta.join(' · '),
                    result.shown ? ` · shown: ${result.shown.tags ? `tags: ${result.shown.tags}` : 'tags: none'}, hint: ${result.shown.hint ? 'yes' : 'no'}` : ''),
                h('span', null,
                    result.same_text ? chip('warn', 'same text for every seed', { title: 'Both seeds gave word-for-word the same caption. Either the seed did not reach the model, or the answer is very settled.' }) : null,
                    h('button', { class: 'ghost small', onclick: () => requestOverlay(title, result.request || {}, result.message || '') }, 'Request'))),
            result.caption ? h('p', null, flagged(result.caption, result.flags || [])) : null,
            (result.flags || []).length ? h('p', { class: 't-help taste-flags' }, chip('warn', 'code checks'), ' ', result.flag_line, '. Flags only: the caption is as the model wrote it.') : null,
            result.error ? notice('error', result.error) : null,
            result.partial ? h('details', null, h('summary', { class: 'hint' }, 'What it had written when it was stopped'), h('p', { class: 'hint' }, result.partial)) : null,
            result.thinking ? h('details', { class: 'taste-think' }, h('summary', null, 'Thinking'), h('pre', null, result.thinking)) : null);
    }

    async function resultsCard() {
        if (!openTrial) return null;
        const d = await api(`/api/trials/${openTrial}`);
        if (!d.hint_modes.includes(shownHints)) shownHints = d.hint_modes[0];
        const columns = `120px repeat(${d.arms.length}, minmax(0, 1fr))`;
        const wantsThinking = d.arms.filter((a) => a.thinking).map((a) => a.id);
        const surprise = d.summary.filter((s) => (wantsThinking.includes(s.arm) ? s.thought < s.captions + s.failed : s.thought > 0));
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' },
                h('h2', null, 'Results', h('span', { class: 't-plain' }, d.label)),
                h('div', { class: 'row' },
                    d.hint_modes.length > 1 ? segmented(d.hint_modes.map((m) => [m, m === 'with' ? 'With hints' : 'Without hints']), shownHints, (m) => { shownHints = m; refreshResults(); }, { label: 'Which results' })
                        : h('span', { class: 't-meta' }, d.hints === 'with' ? 'With hints' : 'Without hints'),
                    h('a', { href: `/api/trials/${d.id}/export`, title: 'One page to read, or to hand to another model for scoring' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                    h('a', { href: `/api/trials/${d.id}/export?format=json`, title: 'The same test with every request, for a script or a model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')))),
            h('p', { class: 't-meta', style: 'margin-bottom:8px' }, `${d.model || 'model not recorded'} · seeds ${d.seeds.join(', ')} · ${d.count} captions · ${d.state}. Nothing here is scored; export the test to hand it to your scoring model.`),
            h('div', { class: 'table-wrap' }, h('table', null,
                h('thead', null, h('tr', null, h('th', null, 'Recipe'), h('th', null, 'Hints'), h('th', { class: 'num' }, 'Captions'), h('th', { class: 'num' }, 'Failed'), h('th', { class: 'num' }, 'Words'), h('th', { class: 'num' }, 'Seconds each'), h('th', { class: 'num' }, 'Thinking seen'), h('th', { class: 'num', title: 'Captions with at least one sentence the code checks flagged' }, 'Flagged'))),
                h('tbody', null, d.summary.map((s) => h('tr', null, h('td', null, s.name), h('td', null, s.hints ? 'with' : 'without'), h('td', { class: 'num' }, s.captions), h('td', { class: 'num' }, s.failed || h('span', { class: 'muted' }, '0')),
                    h('td', { class: 'num' }, s.captions ? `${s.words_low} to ${s.words_high}` : '–'), h('td', { class: 'num' }, s.seconds), h('td', { class: 'num' }, `${s.thought} of ${s.captions + s.failed}`), h('td', { class: 'num' }, s.flagged ? `${s.flagged} of ${s.captions}` : h('span', { class: 'muted' }, '0'))))))),
            h('p', { class: 't-help', style: 'margin-top:8px' }, 'Code checks flag banned words (this dataset\'s Leave-Out Jars', d.banned.length ? `: ${d.banned.length} words` : ', none ticked', '), hedges such as "appears to" or "seems", and a body part\'s own left or right. Quoted text is skipped, and no caption is changed. Flagged sentences are marked below.'),
            surprise.length ? notice('warn', 'Thinking did not follow the recipe in every caption (see "Thinking seen").', 'The server may not take the app\'s thinking switch: click "Test connection" in Candy Shop (Connect), or set thinking in the server itself.') : null,
            d.same_text ? notice('warn', `${plural(d.same_text, 'time')}, every seed gave word-for-word the same caption.`, 'Those are marked below.') : null,
            h('div', { class: 'taste-grid taste-head', style: `grid-template-columns:${columns}` }, h('span'), d.arms.map((a) => h('b', null, a.name, h('span', { class: 'plain' }, a.thinking ? 'thinking on' : 'thinking off')))),
            d.images.map((block) => h('div', { class: 'taste-grid', style: `grid-template-columns:${columns}` },
                h('div', null,
                    h('img', { src: thumbUrl(block.image_id), loading: 'lazy', style: 'cursor:zoom-in', title: 'Click to see the image at full size', onclick: () => viewImage(block.image_id, block.rel), ...pictureSize(block.image_id) }),
                    h('div', { class: 'hint', style: 'word-break:break-all' }, block.rel),
                    h('details', null, h('summary', { class: 'hint' }, 'Tags and hint'),
                        h('p', { class: 'hint' }, h('b', null, `Tags (${block.tags_from || 'tag file'}): `), block.tags || 'none'),
                        h('p', { class: 'hint' }, h('b', null, 'Hint: '), block.note || 'none'))),
                d.arms.map((a) => h('div', null, (block.cells[`${shownHints}|${a.id}`] || []).map((r) => resultCell(r, `${a.name}, ${block.rel}, seed ${r.seed}`)),
                    (block.cells[`${shownHints}|${a.id}`] || []).length ? null : h('span', { class: 'hint' }, 'not run'))))));
    }

    // --- The tab: side and main ------------------------------------------------------

    // The results card is kept from one render to the next and only refreshed, so the page never shrinks
    // while new results load. A page that shrank under the reader is what made it jump to the top.
    let resultsSlot = null, leftSlot = null, testsSlot = null;
    async function render() {
        if (needsDataset(panel)) return;
        resultsSlot = resultsSlot || h('div', { id: 'tasteResults' });
        leftSlot = h('div', null);
        liveSlot = h('div', null, liveView());
        testsSlot = h('div', null, testsCard());
        panel.replaceChildren(h('div', { class: 'cols side-left' }, leftSlot, h('div', null, liveSlot, resultsSlot, testsSlot)));
        renderLeft();
        await refreshResults();
    }

    // The left column redraws on its own when you change a choice there, so nothing on the right moves.
    function renderLeft() {
        if (leftSlot && leftSlot.isConnected) leftSlot.replaceChildren(runCard(), imagesCard());
    }

    // A picture's width and height, so the page keeps room for it before it has loaded.
    function pictureSize(id) {
        const image = (App.dataset.images || []).find((i) => i.id === id);
        return image && image.width && image.height ? { width: image.width, height: image.height } : {};
    }

    // Redraw only the results, so a running test fills in, and a click on a test or on "With hints",
    // changes only this card. The page stays where it was scrolled: the card keeps its height until the
    // new pictures are in, so the page never shrinks under the reader.
    async function refreshResults() {
        const slot = resultsSlot;
        if (!slot || !slot.isConnected) return;
        try {
            const view = await resultsCard();
            if (slot !== resultsSlot) return;
            const y = window.scrollY;
            slot.style.minHeight = `${slot.offsetHeight}px`;
            slot.replaceChildren(view);
            if (window.scrollY !== y) window.scrollTo(0, y);
            const loading = $$('img', slot).filter((img) => !img.complete).map((img) => new Promise((done) => {
                img.addEventListener('load', done, { once: true });
                img.addEventListener('error', done, { once: true });
            }));
            await Promise.race([Promise.all(loading), new Promise((done) => setTimeout(done, 3000))]);
            if (slot.isConnected) slot.style.minHeight = '';
        } catch (err) { toast(err.message, true); }
    }
    const refreshSoon = debounce(refreshResults, 500);

    function markOpenTest() {
        $$('tr[data-trial]', panel).forEach((row) => row.classList.toggle('selected', Number(row.dataset.trial) === openTrial));
    }

    on('trial_text', (event) => {
        if (!live.has(event.order)) return;          // a late update for a caption that has already finished
        live.set(event.order, { ...live.get(event.order), ...event });
        refreshLive();
    });
    on('trial_progress', (event) => {
        const was = page.job && page.job.state;
        page.job = event;
        syncFlights(event.in_flight);
        watch();
        if (was === 'running' && event.state !== 'running') {
            playGumdrops();
            if (App.tab === 'bench') act(null, async () => { await load(); await render(); });
        } else {
            refreshLive();
            if (was === 'running' && event.done !== lastDone && event.trial_id === openTrial) refreshSoon();
        }
        lastDone = event.done;
    });

    App.tabs.bench = {
        show: () => act(null, async () => {
            if (App.dataset.open) await load();
            syncFlights(page.job && page.job.in_flight);
            watch();
            await render();
        }),
        reset: () => { openTrial = null; shownHints = null; resultsSlot = null; },
        // From Recipe Box (Prompts): tick this recipe as an arm, keeping the ones already ticked to compare with.
        useRecipe: (id) => { picked.arms.add(id); showTab('bench'); },
    };
})();
