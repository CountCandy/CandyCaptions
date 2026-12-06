// Taste Test (Test bench), new design: run recipes side by side on the same images, tags and seeds.
// One request writes each caption. Nothing here is written to the dataset folder, and nothing is scored:
// a finished test is exported as one file for you, or another model, to judge.

(function () {
    const panel = $('#panel-bench');
    let mode = localStorage.getItem('benchMode') === 'old' ? 'old' : 'new';
    let book = { recipes: [], sent: [], thinking_control: null };   // the recipes, and what this server is sent
    let page = { images: [], trials: [], job: { state: 'idle' } };
    let openRecipe = null;      // id of the recipe shown in the editor
    let openTrial = null;       // id of the test whose results are shown
    let shownHints = null;      // 'with' or 'without', when a test ran both
    const picked = { arms: new Set(['writing-v2']), images: 'all', hints: 'without', tags: localStorage.getItem('tasteTags') === 'reviewed' ? 'reviewed' : 'files', seeds: '1, 2', limit: 600, label: '' };
    const live = new Map();     // the requests in flight, by their place in the test's order
    let lastDone = 0;

    const SETTINGS = [
        ['temperature', 'Temperature', 'temperature'], ['top_k', 'Top K', 'top_k'], ['top_p', 'Top P', 'top_p'],
        ['min_p', 'Min P', 'min_p'], ['repeat_penalty', 'Repeat penalty', 'repeat_penalty'],
    ];
    const recipe = (id) => book.recipes.find((r) => r.id === id);
    const running = () => page.job && page.job.state === 'running';

    async function load() {
        [book, page] = await Promise.all([api('/api/recipes'), api('/api/trials')]);
        for (const id of [...picked.arms]) if (!recipe(id)) picked.arms.delete(id);
        if (!recipe(openRecipe)) openRecipe = book.recipes[0] ? book.recipes[0].id : null;
        if (openTrial && !page.trials.some((t) => t.id === openTrial)) openTrial = null;
        if (!openTrial && page.trials.length) openTrial = page.trials[0].id;
    }

    // --- Recipes -------------------------------------------------------------

    function recipeCard() {
        const r = recipe(openRecipe);
        if (!r) return null;
        const locked = r.locked;
        const draft = JSON.parse(JSON.stringify(r));
        const box = (key, rows, note) => h('div', { class: 'field' },
            h('label', null, note[0], h('span', { class: 'plain' }, note[1])),
            h('textarea', { rows, value: r[key] || '', disabled: locked, oninput: (e) => { draft[key] = e.target.value; } }));
        const number = ([key, label, needs]) => {
            const ignored = !book.sent.includes(needs);
            return h('div', { class: 'taste-number' + (ignored ? ' grayed' : ''), title: ignored ? 'This model server is not sent this setting. Set it in the server itself.' : '' },
                h('label', null, label),
                h('input', { type: 'number', step: 'any', value: r.sampling[key] == null ? '' : r.sampling[key], placeholder: 'server\'s own', disabled: locked,
                    oninput: (e) => { draft.sampling[key] = e.target.value; } }));
        };
        const thinking = h('input', { type: 'checkbox', checked: !!r.thinking.caption, disabled: locked, onchange: (e) => { draft.thinking.caption = e.target.checked; } });
        const minPNote = !book.sent.includes('min_p') && r.sampling.min_p != null
            ? h('p', { class: 'hint taste-warn' }, `This model server is not sent Min P. To use Min P ${r.sampling.min_p}, set it in the model's own settings in the server (in LM Studio: My Models, the gear next to the model, Inference).`) : null;
        const thinkNote = !book.thinking_control
            ? h('p', { class: 'hint taste-warn' }, 'The app has not found a way to switch thinking for each request on this server, so the model thinks or not as the server is set. Click "Test connection" in the Candy Shop (Connect) tab with the model loaded; each result shows whether thinking was seen.') : null;
        const save = h('button', { onclick: (e) => act(e.target, async () => {
            book = await api(`/api/recipes/${r.id}`, 'PUT', draft);
            toast(`Saved "${r.name}".`);
            render();
        }) }, 'Save recipe');
        return h('div', { class: 'card' },
            h('div', { class: 'spread' },
                h('h2', null, candy('Recipes', 'the prompt and settings for a test arm')),
                h('div', { class: 'row' }, book.recipes.map((item) => h('button', {
                    class: 'quiet small' + (item.id === openRecipe ? ' taste-on' : ''), onclick: () => { openRecipe = item.id; render(); },
                }, item.name, item.not_ready ? ' ⚠' : '')))),
            h('p', { class: 'hint', style: 'margin:6px 0 12px' }, r.about || 'Your own recipe.',
                locked ? ' Every box below is read-only.' : ''),
            r.not_ready ? h('p', { class: 'hint taste-warn' }, r.not_ready) : null,
            h('div', { class: 'grid2 wide-right' },
                h('div', null,
                    r.builtin ? null : h('div', { class: 'field' }, h('label', null, 'Name'), h('input', { type: 'text', value: r.name, oninput: (e) => { draft.name = e.target.value; } })),
                    box('request', 3, ['Request', 'the message sent with the image']),
                    box('tags_line', 2, ['Tags line', 'added when the image has tags; {tags} is the list']),
                    box('note_line', 2, ['Hint line', 'added when hints are on and the image has one; {note} is the hint']),
                    h('label', { class: 'check' }, thinking, 'Thinking on for the caption', h('span', { class: 'plain' }, 'slower; settles conflicts between a tag and a hint')),
                    thinkNote,
                    h('div', { class: 'taste-numbers' }, SETTINGS.map(number)),
                    minPNote,
                    h('div', { class: 'taste-numbers' },
                        h('div', { class: 'taste-number' }, h('label', { title: 'Room for the caption itself, in tokens. 700 is about 500 words.' }, 'Longest answer'),
                            h('input', { type: 'number', value: r.max_tokens, disabled: locked, oninput: (e) => { draft.max_tokens = e.target.value; } })),
                        h('div', { class: 'taste-number' }, h('label', { title: 'Extra room for thinking, in tokens, on top of the answer.' }, 'Thinking room'),
                            h('input', { type: 'number', value: r.max_tokens_thinking, disabled: locked, oninput: (e) => { draft.max_tokens_thinking = e.target.value; } })),
                        h('div', { class: 'taste-number' }, h('label', { title: 'The image is scaled down so its longer side is this many pixels before it is sent.' }, 'Image long side'),
                            h('input', { type: 'number', value: r.long_side, disabled: locked, oninput: (e) => { draft.long_side = e.target.value; } })))),
                box('system', 22, ['System prompt', r.id === 'old-baseline' ? 'paste your prompt writer here; it is kept on this computer only' : 'the standing instructions for the model'])),
            h('div', { class: 'row', style: 'margin-top:6px' },
                locked ? null : save,
                h('button', { class: 'quiet', title: 'Make a copy you can change. Each version keeps its own results.', onclick: (e) => act(e.target, async () => {
                    const name = prompt('Name the copy, such as "v3: shorter style rule"', `${r.name} (copy)`);
                    if (name === null) return;
                    const made = await api(`/api/recipes/${r.id}/duplicate`, 'POST', { name });
                    book = made;
                    openRecipe = made.id;
                    render();
                }) }, 'Duplicate'),
                locked ? null : h('button', { class: 'quiet', onclick: (e) => act(e.target, async () => {
                    if (!confirm(r.builtin ? `Put "${r.name}" back as it came? Your pasted text is removed.` : `Delete "${r.name}"? Tests already run with it keep their own copy.`)) return;
                    book = await api(`/api/recipes/${r.id}`, 'DELETE');
                    picked.arms.delete(r.builtin ? '' : r.id);
                    openRecipe = r.builtin ? r.id : book.recipes[0].id;
                    render();
                }) }, r.builtin ? 'Reset' : 'Delete')));
    }

    // --- Images --------------------------------------------------------------

    const inTest = () => (picked.images === 'pins' ? page.images.filter((i) => i.pinned) : page.images);

    function imagesCard() {
        const pinned = page.images.filter((i) => i.pinned).length;
        const set = inTest();
        const untagged = set.filter((i) => !i.tags).length, hinted = set.filter((i) => i.note).length;
        const choice = (value, label) => h('label', { class: 'check' },
            h('input', { type: 'radio', name: 'tasteImages', checked: picked.images === value, onchange: () => { picked.images = value; render(); } }), label);
        return h('div', { class: 'card' },
            h('h2', null, candy('Sampler Box', 'the images this test runs on')),
            h('div', { class: 'row', style: 'margin:8px 0' },
                choice('all', `Every image in the folder (${page.images.length})`),
                choice('pins', `Only the pinned images (${pinned})`)),
            h('p', { class: 'hint' }, `${set.length} image${set.length === 1 ? '' : 's'} in this test: ${hinted} with a hint, ${set.length - untagged} with tags. `,
                'Click a picture to see it large and write its hint. Click the star to pin it.'),
            untagged ? h('p', { class: 'hint taste-warn' }, `${untagged} of them ${untagged === 1 ? 'has' : 'have'} no tag file. Tag them in the Pantry (Images) tab first, with "let the model check the tags" left unticked, or the model gets no tags for them.`) : null,
            h('div', { class: 'thumbs', style: 'margin-top:10px' }, page.images.map((image) => {
                const star = h('button', { class: 'pin' + (image.pinned ? ' on' : ''), title: 'Pin to the Sampler Box', onclick: (e) => {
                    e.stopPropagation();
                    act(null, async () => { await api('/api/test/pin', 'POST', { id: image.id, pinned: !image.pinned }); image.pinned = !image.pinned; render(); });
                } }, '★');
                return h('div', { class: 'thumb' + (picked.images === 'pins' && !image.pinned ? ' taste-out' : ''), onclick: () => viewImage(image.id, image.rel, [], { value: image.note, onsave: (saved) => { image.note = saved; render(); } }) },
                    h('img', { src: thumbUrl(image.id), loading: 'lazy' }), star,
                    h('div', { class: 'name', title: image.rel }, image.rel),
                    h('div', { class: 'chips' },
                        h('span', { class: 'chip ' + (image.tags ? 'neutral' : 'health') }, image.tags ? `${image.tags} tags` : 'no tags'),
                        h('span', { class: 'chip ' + (image.note ? 'good' : 'neutral'), title: image.note || 'No hint written' }, image.note ? 'hint ✓' : 'no hint')));
            })));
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
        const arms = book.recipes.map((r) => h('label', { class: 'check', title: r.not_ready || r.about || '' },
            h('input', { type: 'checkbox', checked: picked.arms.has(r.id), disabled: !!r.not_ready, onchange: (e) => { if (e.target.checked) picked.arms.add(r.id); else picked.arms.delete(r.id); render(); } }),
            r.name, h('span', { class: 'plain' }, r.not_ready ? 'not ready: paste the prompt first' : (r.thinking.caption ? 'thinking on' : 'thinking off'))));
        const busy = running();
        const go = h('button', { disabled: busy || !total, onclick: (e) => act(e.target, async () => {
            live.clear();
            const started = await api('/api/trials/start', 'POST', { label: picked.label, arms: [...picked.arms], images: picked.images, hints: picked.hints, tags: picked.tags, seeds, limit: picked.limit });
            page = started;
            openTrial = started.trial_id;
            shownHints = null;
            render();
        }) }, busy ? 'Running…' : `Run the test (${total} captions)`);
        const stop = busy ? h('button', { class: 'quiet', disabled: page.job.stopping, onclick: (e) => act(e.target, async () => { page = await api('/api/trials/stop', 'POST'); refreshLive(); e.target.textContent = 'Stopping after the captions in flight…'; }) },
            page.job.stopping ? 'Stopping after the captions in flight…' : 'Cancel') : null;
        return h('div', { class: 'card' },
            h('h2', null, candy('Take a Bite', 'run the test')),
            h('div', { class: 'grid2', style: 'margin-top:10px' },
                h('div', null,
                    h('label', null, 'Recipes to compare', h('span', { class: 'plain' }, 'each one is an arm; every arm gets the same images, tags and seeds')),
                    arms),
                h('div', null,
                    h('div', { class: 'field' }, h('label', null, 'Tags', h('span', { class: 'plain' }, `${set.filter((i) => i.reviewed).length} of ${set.length} reviewed in Label Maker (Tags)`)),
                        h('select', { onchange: (e) => { picked.tags = e.target.value; localStorage.setItem('tasteTags', picked.tags); } },
                            [['files', 'From the tag files'], ['reviewed', 'Reviewed in Label Maker (Tags); the tag file where not reviewed']].map(([value, label]) => h('option', { value, selected: picked.tags === value }, label)))),
                    h('div', { class: 'field' }, h('label', null, 'Hints'),
                        h('select', { onchange: (e) => { picked.hints = e.target.value; render(); } },
                            [['without', 'Without hints'], ['with', 'With hints'], ['both', 'Both: first without, then with']].map(([value, label]) => h('option', { value, selected: picked.hints === value }, label)))),
                    h('div', { class: 'row' },
                        h('div', { class: 'field grow' }, h('label', null, 'Seeds', h('span', { class: 'plain' }, 'one caption per seed')),
                            h('input', { type: 'text', value: picked.seeds, onchange: (e) => { picked.seeds = e.target.value; render(); } })),
                        h('div', { class: 'field grow' }, h('label', { title: 'A request that runs longer than this is stopped by the loop guard and the image is marked.' }, 'Time limit', h('span', { class: 'plain' }, 'seconds per caption')),
                            h('input', { type: 'number', min: 30, max: 3600, value: picked.limit, onchange: (e) => { picked.limit = Number(e.target.value) || 600; } }))),
                    h('div', { class: 'field' }, h('label', null, 'Name this test'),
                        h('input', { type: 'text', value: picked.label, placeholder: 'such as "16 reference images, baseline against v2"', oninput: (e) => { picked.label = e.target.value; } })))),
            h('div', { class: 'row' }, go, stop,
                h('button', { class: 'quiet', onclick: showRequest }, 'Show the exact request'),
                h('span', { class: 'hint' }, App.settings.model ? `Model: ${App.settings.model} · ${App.settings.requests_at_once || 4} at once` : 'No model chosen yet: pick one in the Candy Shop (Connect) tab.')),
            h('div', { id: 'tasteLive' }, liveView()));
    }

    // One small box per caption being written. The thinking box keeps its open or closed state between updates.
    const thinkingOpen = new Map();
    function flightBox(card) {
        const think = card.thinking ? h('details', { class: 'taste-think', open: thinkingOpen.has(card.order) ? thinkingOpen.get(card.order) : !card.text,
            ontoggle: (e) => thinkingOpen.set(card.order, e.target.open) },
            h('summary', null, 'Thinking', h('span', { class: 'plain' }, 'not part of the caption')), h('pre', null, card.thinking.slice(-1500))) : null;
        return h('div', { class: 'taste-flight' },
            h('div', { class: 'hint', title: card.rel }, h('b', null, card.rel)),
            h('div', { class: 'hint' }, `Seed ${card.seed} · ${card.hints ? 'with' : 'without'} hint · ${card.seconds || 0} s · ${card.arm}`),
            think,
            h('p', { class: 'taste-text' }, card.text || (card.thinking ? '' : 'Waiting for the first words…')));
    }

    function liveView() {
        const job = page.job || {};
        if (job.state !== 'running') return job.message ? h('p', { class: 'hint', style: 'margin-top:12px' }, job.message) : null;
        const cards = [...live.values()].sort((a, b) => a.order - b.order);
        return h('div', { class: 'taste-live', role: 'status' },
            h('div', { class: 'spread' },
                h('b', null, `${job.done} of ${job.total} captions done`, job.failed ? `, ${job.failed} failed` : ''),
                h('span', { class: 'hint' }, job.stopping ? 'Stopping: no new caption is started; the ones in flight finish.'
                    : cards.length ? `${cards.length} being written now (up to ${job.at_once || 1} at once)` : 'Getting ready…')),
            h('div', { class: 'taste-bar' }, h('i', { style: `width:${job.total ? (job.done / job.total) * 100 : 0}%` })),
            h('div', { class: 'taste-flights' }, cards.map(flightBox)));
    }

    function refreshLive() {
        const slot = $('#tasteLive');
        if (slot && mode === 'new') slot.replaceChildren(liveView());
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
            h('h2', null, candy('Test Batches', 'every test run on this folder')),
            page.trials.length ? h('table', { style: 'margin-top:8px' },
                h('tr', null, h('th', null, 'Test'), h('th', null, 'Recipes'), h('th', null, 'Images'), h('th', null, 'Hints'), h('th', null, 'Captions'), h('th', null, 'Export'), h('th')),
                page.trials.map((t) => h('tr', { class: t.id === openTrial ? 'taste-row-on' : '', 'data-trial': t.id },
                    h('td', null, h('a', { href: '#', onclick: (e) => { e.preventDefault(); openTrial = t.id; shownHints = null; markOpenTest(); refreshResults(); } }, t.label),
                        h('div', { class: 'hint' }, `${new Date(t.created * 1000).toLocaleString()} · ${t.model || 'model not recorded'}`)),
                    h('td', null, t.arms.join(' · ')),
                    h('td', null, t.images),
                    h('td', null, t.hints),
                    h('td', null, t.count, t.state === 'done' ? '' : h('div', { class: 'hint' }, t.state)),
                    h('td', null, h('a', { href: `/api/trials/${t.id}/export`, title: 'One page to read, or to hand to another model for scoring' }, h('button', { class: 'quiet small' }, 'To read (.md)')), ' ',
                        h('a', { href: `/api/trials/${t.id}/export?format=json`, title: 'The same test with every request, for a script or a model' }, h('button', { class: 'quiet small' }, 'Full (.json)'))),
                    h('td', null, h('button', { class: 'quiet icon-btn', title: 'Remove this test', disabled: running() && page.job.trial_id === t.id, onclick: (e) => act(e.target, async () => {
                        if (!confirm(`Remove the test "${t.label}"? Nothing in the dataset folder changes.`)) return;
                        page = await api(`/api/trials/${t.id}`, 'DELETE');
                        if (openTrial === t.id) openTrial = page.trials.length ? page.trials[0].id : null;
                        render();
                    }) }, '✕')))))
                : h('p', { class: 'hint', style: 'margin-top:8px' }, 'No tests yet. Each test is kept here with the exact recipes it ran with.'));
    }

    function resultCell(result, title) {
        const meta = [`seed ${result.seed}`, `${result.words} words`, `${result.seconds} s`, result.thought ? 'thinking seen' : 'no thinking seen'];
        return h('div', { class: 'taste-result' + (result.error && !result.caption ? ' failed' : '') },
            h('div', { class: 'spread' },
                h('span', { class: 'hint' }, meta.join(' · '),
                    result.shown ? ` · shown: ${result.shown.tags ? `tags: ${result.shown.tags}` : 'tags: none'}, hint: ${result.shown.hint ? 'yes' : 'no'}` : ''),
                h('span', null,
                    result.same_text ? h('span', { class: 'chip health', title: 'Both seeds gave word-for-word the same caption. Either the seed did not reach the model, or the answer is very settled.' }, '= same text for every seed') : null,
                    h('button', { class: 'quiet small', onclick: () => requestOverlay(title, result.request || {}, result.message || '') }, 'Request'))),
            result.caption ? h('p', null, result.caption) : null,
            result.error ? h('p', { class: 'hint taste-warn' }, result.error) : null,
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
            h('div', { class: 'spread' },
                h('h2', null, 'Results: ', d.label),
                d.hint_modes.length > 1 ? h('div', { class: 'row' }, d.hint_modes.map((m) => h('button', {
                    class: 'quiet small' + (m === shownHints ? ' taste-on' : ''), onclick: () => { shownHints = m; refreshResults(); },
                }, m === 'with' ? 'With hints' : 'Without hints'))) : h('span', { class: 'hint' }, d.hints === 'with' ? 'With hints' : 'Without hints')),
            h('p', { class: 'hint', style: 'margin:6px 0' }, `${d.model || 'model not recorded'} · seeds ${d.seeds.join(', ')} · ${d.count} captions · ${d.state}. Nothing here is scored; use Export above to hand the test to your scoring model.`),
            h('table', { style: 'margin:8px 0 4px' },
                h('tr', null, h('th', null, 'Recipe'), h('th', null, 'Hints'), h('th', null, 'Captions'), h('th', null, 'Failed'), h('th', null, 'Words'), h('th', null, 'Seconds each'), h('th', null, 'Thinking seen')),
                d.summary.map((s) => h('tr', null, h('td', null, s.name), h('td', null, s.hints ? 'with' : 'without'), h('td', null, s.captions), h('td', null, s.failed || h('span', { class: 'muted' }, '0')),
                    h('td', null, s.captions ? `${s.words_low} to ${s.words_high}` : '–'), h('td', null, s.seconds), h('td', null, `${s.thought} of ${s.captions + s.failed}`)))),
            surprise.length ? h('p', { class: 'hint taste-warn' }, 'Thinking did not follow the recipe in every caption (see "Thinking seen" above). The model server may not be taking the app\'s thinking switch: click "Test connection" in the Candy Shop (Connect) tab, or set thinking in the server itself.') : null,
            d.same_text ? h('p', { class: 'hint taste-warn' }, `${d.same_text} time${d.same_text === 1 ? '' : 's'}, every seed gave word-for-word the same caption. Those are marked below.`) : null,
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

    // --- The tab ---------------------------------------------------------------

    function switcher() {
        const button = (value, label, plain) => h('button', { class: 'quiet' + (mode === value ? ' taste-on' : ''), onclick: () => { mode = value; localStorage.setItem('benchMode', value); App.tabs.bench.show(); } },
            label, h('span', { class: 'plain' }, plain));
        return h('div', { class: 'row', style: 'margin-bottom:14px' },
            button('new', 'Recipe tests', 'the new design: one request writes the caption'),
            button('old', 'Old test bench', 'the field recipes; kept until the new design replaces them'));
    }

    // The results card is kept from one render to the next and only refreshed, so the page never shrinks
    // while new results load. A page that shrank under the reader is what made it jump to the top.
    let resultsSlot = null;
    async function render() {
        if (mode === 'old') {
            panel.replaceChildren(switcher(), App.tabs.benchOld.host);
            return;
        }
        if (needsDataset(panel)) return;
        resultsSlot = resultsSlot || h('div', { id: 'tasteResults' });
        panel.replaceChildren(switcher(), recipeCard(), imagesCard(), runCard(), testsCard(), resultsSlot);
        await refreshResults();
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
        if (!slot || !slot.isConnected || mode !== 'new') return;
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
        $$('tr[data-trial]', panel).forEach((row) => row.classList.toggle('taste-row-on', Number(row.dataset.trial) === openTrial));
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
        if (was === 'running' && event.state !== 'running') {
            playGumdrops();
            if (App.tab === 'bench' && mode === 'new') act(null, async () => { await load(); await render(); });
        } else {
            refreshLive();
            if (was === 'running' && event.done !== lastDone && event.trial_id === openTrial) refreshSoon();
        }
        lastDone = event.done;
    });

    App.tabs.bench = {
        show: () => act(null, async () => {
            if (mode === 'old') { await render(); await App.tabs.benchOld.show(); return; }
            if (App.dataset.open) await load();
            syncFlights(page.job && page.job.in_flight);
            await render();
        }),
        reset: () => { openTrial = null; shownHints = null; resultsSlot = null; if (App.tabs.benchOld.reset) App.tabs.benchOld.reset(); },
    };
})();
