// Taste Test (Test bench): run recipes side by side on the same images, tags and seeds.
// Four kinds of test: captions (caption recipes as arms), the tag check (tag-check prompts with their thinking
// as arms, your tag notes replayed in every arm), the tagging systems (Classic and Hybrid B, each with a prompt, as arms),
// and the tagger's threshold lists (no model needed).
// Nothing here is written to the dataset folder, and nothing is scored: a finished test is exported as one file
// for you, or another model, to judge. The recipes themselves are written in Recipe Box (Prompts); its
// "Test in Taste Test" button ticks one here.

(function () {
    const panel = $('#panel-bench');
    let book = { recipes: [], sent: [], thinking_control: null };   // the recipes, and what this server is sent
    let page = { images: [], trials: [], job: { state: 'idle' } };
    let openTrial = null;       // id of the test whose results are shown
    let shownHints = null;      // 'with' or 'without', when a test ran both
    const picked = { arms: new Set(['writing-v2']), images: 'all', hints: 'without', tags: localStorage.getItem('tasteTags') === 'reviewed' ? 'reviewed' : 'files', seeds: '1, 2', limit: 600, label: '' };
    // What is tested: 'caption', 'tags' (the tag check), 'tagging' (the tagging systems) or 'levels' (the tagger's threshold lists).
    // Each arm is a system with the prompt the model gets; an empty recipe means "the one this dataset uses".
    const sysPicked = { arms: [{ system: 'hybrid-b', recipe: '' }, { system: 'classic', recipe: '' }], hints: 'with', seeds: '1' };
    const SYSTEMS = [['classic', 'Classic', 'the tag file as it is now, then the tag check'],
        ['hybrid-b', 'Hybrid B', 'three taggers vote; weak lone tags are dropped by code; the model audits the rest, picks one where tags cannot all be true, and picks the viewpoint, framing and gaze from menus']];
    // Bad Apples (the caption check): which methods run, on which captions, and which results are shown.
    const applePicked = { methods: new Set(['both']), source: 'files', sourceArm: '', recipe: 'critic', thinking: true, show: 'all' };
    // Your own tags: the list being tried (null until the page gives the dataset's), the prompts, the seeds.
    const ownPicked = { which: 'own', list: null, arms: new Set(), seeds: '1, 2, 3', thinking: true };
    let what = ['caption', 'tags', 'tagging', 'levels', 'apples', 'owntags'].includes(localStorage.getItem('tasteWhat')) ? localStorage.getItem('tasteWhat') : 'caption';
    // The tag-check test's own choices. Its default arms are the thinking test: both on against both off.
    const tagPicked = { arms: [{ recipe: 'prompt-c', check: true, notes: true }, { recipe: 'prompt-c', check: false, notes: false }],
        hints: 'with', notes: 'now', seeds: '1' };
    let warnings = [];          // the one-change warnings for the arms picked now
    const live = new Map();     // the requests in flight, by their place in the test's order
    let lastDone = 0;

    const recipe = (id) => book.recipes.find((r) => r.id === id);
    const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
    const running = () => page.job && page.job.state === 'running';
    const watch = () => { if (running()) watchJob('trial', '/api/trials/status', (status) => [{ type: 'trial_progress', ...status }]); };

    async function load() {
        [book, page] = await Promise.all([api('/api/recipes'), api('/api/trials')]);
        for (const id of [...picked.arms]) if (!recipe(id)) picked.arms.delete(id);
        const tagDefault = (book.recipes.find((r) => r.step === 'tags' && r.default) || {}).id || 'prompt-c';
        for (const arm of tagPicked.arms) if (!recipe(arm.recipe)) arm.recipe = tagDefault;
        if (tagPicked.notes !== 'now' && tagPicked.notes !== 'none' && !page.trials.some((t) => String(t.id) === tagPicked.notes)) tagPicked.notes = 'now';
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
        if (what === 'owntags') { toast('The request is built for each image as the test runs. Every answer has a "Request" button once it is done.'); return; }
        if (what === 'apples') { toast('The critic\'s request is built from each caption as the check runs. Every critic result has a "Request" button once it is done.'); return; }
        if (what === 'tagging') { toast('A tagging-system test builds each request from the taggers\' readings as it runs. Every result has a "Request" button once it is done.'); return; }
        if (what === 'tags') {
            const first = inTest().find((i) => i.tags), arm = tagPicked.arms[0];
            if (!first || !arm) { toast('Pick at least one tagged image and one arm first.', true); return; }
            act(null, async () => {
                const data = await api('/api/trials/request', 'POST', { id: first.id, recipe: arm.recipe, hints: tagPicked.hints !== 'without', thinking: arm.check });
                requestOverlay(`${recipe(arm.recipe).name} (the check), ${first.rel}`, data.body, data.message);
            });
            return;
        }
        const first = inTest()[0], arm = [...picked.arms][0];
        if (!first || !arm) { toast('Pick at least one image and one recipe first.', true); return; }
        act(null, async () => {
            const data = await api('/api/trials/request', 'POST', { id: first.id, recipe: arm, hints: picked.hints !== 'without', tags: picked.tags });
            requestOverlay(`${recipe(arm).name}, ${first.rel}`, data.body, data.message, null, data.then || '');
        });
    }

    // The one-change warning, asked for whenever the arms change, shown under them.
    let warnSlot = null;
    const warnView = () => (warnings.length ? h('div', { class: 'stack', style: 'margin-bottom:12px' }, warnings.map((w) => notice('warn', 'More than one change.', w))) : null);
    const checkArms = debounce(() => act(null, async () => {
        const body = what === 'tags' ? { kind: 'tags', tag_arms: tagPicked.arms } : { arms: [...picked.arms] };
        warnings = (await api('/api/trials/warnings', 'POST', body)).warnings;
        if (warnSlot && warnSlot.isConnected) warnSlot.replaceChildren(warnView() || '');
    }), 300);

    function whatField(busy) {
        return field('What to test', segmented([['caption', 'Captions'], ['tags', 'Tag check'], ['tagging', 'Tagging systems'], ['levels', 'Tagger thresholds'], ['owntags', 'Own tags and styles'], ['apples', 'Caption check']], what, (value) => {
            what = value;
            localStorage.setItem('tasteWhat', value);
            warnings = [];
            checkArms();
            renderLeft();
            refreshResults();
        }, { label: 'What to test', disabled: busy }));
    }

    // `sheet`: step 1 of a two-step recipe ({ request, message } and, once it ran, text), shown before the caption request.
    // `then`: for a preview, what step 2's message will be once the fact sheet exists.
    function requestOverlay(title, body, message, sheet = null, then = '') {
        const system = (((body || {}).messages || []).find((m) => m.role === 'system') || {}).content || '(none)';
        const users = ((body || {}).messages || []).filter((m) => m.role === 'user');
        const sighted = !!users.length && Array.isArray(users[users.length - 1].content);
        const step2Title = then || sighted ? 'Step 2: the message sent after the image' : 'Step 2: the message, with no image';
        const first = sheet ? ((((sheet.request || {}).messages || []).find((m) => m.role === 'system') || {}).content || '(none)') : '';
        overlay(h('div', { class: 'modal' },
            h('h2', null, 'Exact request: ', title),
            h('p', { class: 'hint', style: 'margin:6px 0 12px' }, sheet || then ? 'A two-step recipe sends two requests for this caption. Step 1: one image and your hints, no tags. Step 2: the image again (unless the recipe switches that off), then the fact sheet, the tags and your hints. Nothing from any other image is in either.'
                : 'This is everything the model is sent for this caption: one image and the text below. Nothing from any other image is in it.'),
            sheet ? [h('h3', null, 'Step 1: the message sent with the image'), h('pre', { class: 'payload' }, sheet.message || (((sheet.request || {}).messages || []).filter((m) => m.role === 'user').map((m) => (Array.isArray(m.content) ? m.content.filter((x) => x.type === 'text').map((x) => x.text).join('\n') : m.content))[0]) || ''),
                sheet.text || sheet.error ? [h('h3', { style: 'margin-top:12px' }, 'The fact sheet it wrote'), h('pre', { class: 'payload' }, sheet.text || `(failed: ${sheet.error})`)] : null,
                h('details', null, h('summary', { class: 't-meta' }, 'Step 1\'s system prompt'), h('pre', { class: 'payload' }, first)),
                h('details', null, h('summary', { class: 't-meta' }, 'Step 1\'s whole request, as sent'), h('pre', { class: 'payload' }, JSON.stringify(sheet.request || {}, null, 2))),
                h('h3', { style: 'margin-top:12px' }, step2Title)] : null,
            then ? [h('h3', null, 'Step 1: the message sent with the image'), h('pre', { class: 'payload' }, message),
                h('h3', { style: 'margin-top:12px' }, step2Title), h('pre', { class: 'payload' }, then),
                h('p', { class: 'hint' }, 'Shown below: step 1\'s request. Step 2\'s system prompt is the recipe\'s caption prompt.')] : null,
            sheet || then ? null : h('h3', null, 'The message sent with the image'), then ? null : h('pre', { class: 'payload' }, message),
            h('h3', { style: 'margin-top:12px' }, 'System prompt'), h('pre', { class: 'payload' }, system),
            h('h3', { style: 'margin-top:12px' }, 'The whole request, as sent'), h('pre', { class: 'payload' }, JSON.stringify(body, null, 2))), { center: true });
    }

    function runCard() {
        if (what === 'tags') return tagRunCard();
        if (what === 'tagging') return systemsRunCard();
        if (what === 'levels') return levelsRunCard();
        if (what === 'apples') return applesRunCard();
        if (what === 'owntags') return ownRunCard();
        const set = inTest();
        const modes = picked.hints === 'both' ? 2 : 1;
        const seeds = picked.seeds.split(/[\s,]+/).filter(Boolean);
        const total = picked.arms.size * set.length * seeds.length * modes;
        const pinned = page.images.filter((i) => i.pinned).length;
        const busy = running();
        const kindName = { style: 'Style', character: 'Character', concept: 'Concept' };
        const arms = book.recipes.filter((r) => r.step === 'caption').map((r) => choice('checkbox', r.name, {
            checked: picked.arms.has(r.id), disabled: !!r.not_ready || busy, title: r.not_ready || r.about || '',
            help: r.not_ready ? 'Not ready yet: open it in Recipe Box (Prompts) to see why.'
                : [kindName[r.kind] ? `${kindName[r.kind]}${r.default ? ' default' : ''}` : null, r.thinking.caption ? 'thinking on' : 'thinking off'].filter(Boolean).join(' · '),
            onchange: (e) => { if (e.target.checked) picked.arms.add(r.id); else picked.arms.delete(r.id); checkArms(); renderLeft(); } }));
        const go = h('button', { disabled: busy || !total, onclick: (e) => act(e.target, async () => {
            live.clear();
            const started = await api('/api/trials/start', 'POST', { label: picked.label, arms: [...picked.arms], images: picked.images, hints: picked.hints, tags: picked.tags, seeds, limit: picked.limit });
            page = started;
            watch();
            openTrial = started.trial_id;
            shownHints = null;
            render();
        }) }, busy ? 'Running…' : `Run the test (${total} captions)`);
        const stop = busy ? stopButton() : null;
        warnSlot = h('div', null, warnView());
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Take a Bite', h('span', { class: 't-plain' }, 'run a test'))),
            whatField(busy),
            field(h('span', null, 'Recipes to compare'), h('div', null, arms,
                h('button', { class: 'ghost small', onclick: () => showTab('recipes') }, 'Write or change recipes in Recipe Box (Prompts)')),
                { help: 'Each recipe is an arm. Every arm gets the same images, tags and seeds. A test is fairest when two arms differ in one thing.' }),
            warnSlot,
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

    // The tag-check test: each arm is a tag-check prompt with its thinking for the check and for the notes.
    function tagRunCard() {
        const set = inTest().filter((i) => i.tags);
        const busy = running();
        const modes = tagPicked.hints === 'both' ? 2 : 1;
        const seeds = tagPicked.seeds.split(/[\s,]+/).filter(Boolean);
        const total = tagPicked.arms.length * set.length * seeds.length * modes;
        const pinned = page.images.filter((i) => i.pinned).length;
        const prompts = book.recipes.filter((r) => r.step === 'tags');
        const changed = () => { checkArms(); renderLeft(); };
        const armRow = (arm, n) => h('div', { class: 'taste-arm' },
            h('select', { 'aria-label': `Arm ${n + 1}: the tag-check prompt`, disabled: busy, onchange: (e) => { arm.recipe = e.target.value; changed(); } },
                prompts.map((r) => h('option', { value: r.id, selected: r.id === arm.recipe }, `${r.name}${r.default ? ' · default' : ''}`))),
            toggle('Thinking for the check', { checked: arm.check, disabled: busy, onchange: (e) => { arm.check = e.target.checked; changed(); } }),
            toggle('Thinking for the notes', { checked: arm.notes, disabled: busy, onchange: (e) => { arm.notes = e.target.checked; changed(); } }),
            h('button', { class: 'ghost small icon', title: 'Remove this arm', 'aria-label': `Remove arm ${n + 1}`, disabled: busy || tagPicked.arms.length < 2,
                onclick: () => { tagPicked.arms.splice(n, 1); changed(); } }, '✕'));
        const earlier = page.trials.filter((t) => t.kind === 'tags' && t.notes);
        const withNotes = set.filter((i) => i.tag_notes).length;
        const go = h('button', { disabled: busy || !total, onclick: (e) => act(e.target, async () => {
            live.clear();
            const started = await api('/api/trials/start', 'POST', { kind: 'tags', label: picked.label, tag_arms: tagPicked.arms, images: picked.images,
                hints: tagPicked.hints, notes: tagPicked.notes, seeds, limit: picked.limit });
            page = started;
            watch();
            openTrial = started.trial_id;
            shownHints = null;
            render();
        }) }, busy ? 'Running…' : `Run the test (${total} tag checks)`);
        warnSlot = h('div', null, warnView());
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Take a Bite', h('span', { class: 't-plain' }, 'run a test'))),
            whatField(busy),
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'The tag check, then your tag notes, run side by side. Nothing changes in Label Maker (Tags) or in any tag file: the results stay in the test.'),
            field('Arms', h('div', null, tagPicked.arms.map(armRow),
                h('button', { class: 'ghost small', disabled: busy, onclick: () => { tagPicked.arms.push({ recipe: (prompts[0] || {}).id || 'prompt-c', check: true, notes: true }); changed(); } }, 'Add an arm')),
                { help: 'The first two are the thinking test: both on against both off. Change the prompts in Recipe Box (Prompts).' }),
            warnSlot,
            field('Tag notes', h('select', { disabled: busy, onchange: (e) => { tagPicked.notes = e.target.value; } },
                h('option', { value: 'now', selected: tagPicked.notes === 'now' }, `The tag notes in Label Maker now (${withNotes} of ${set.length} images)`),
                earlier.map((t) => h('option', { value: String(t.id), selected: tagPicked.notes === String(t.id) }, `Saved with "${t.label}" (${plural(t.notes, 'image')})`)),
                h('option', { value: 'none', selected: tagPicked.notes === 'none' }, 'None: the check only')),
                { plain: 'the same in every arm', help: 'Each arm sends them after its own first reply, as Label Maker does. They are saved with the test, so a later test can send the very same notes.' }),
            field('Images', segmented([['all', `Every tagged image (${page.images.filter((i) => i.tags).length})`], ['pins', `Pinned (${pinned})`]], picked.images, (value) => { picked.images = value; renderLeft(); }, { label: 'Images', disabled: busy })),
            field('Hints', segmented([['with', 'With'], ['without', 'Without'], ['both', 'Both']], tagPicked.hints, (value) => { tagPicked.hints = value; renderLeft(); }, { label: 'Hints', disabled: busy }),
                { help: 'The tag check is sent each image\'s hint in Label Maker; "With" is the same.' }),
            h('div', { class: 'fields' },
                field('Seeds', h('input', { type: 'text', value: tagPicked.seeds, disabled: busy, onchange: (e) => { tagPicked.seeds = e.target.value; renderLeft(); } }), { help: 'One check (and notes reply) per seed.' }),
                field('Time limit', h('div', { class: 'with-unit' }, h('input', { type: 'number', class: 'narrow', min: 30, max: 3600, value: picked.limit, disabled: busy, onchange: (e) => { picked.limit = Number(e.target.value) || 600; } }), h('span', null, 'seconds')),
                    { help: 'For each request.' })),
            field('Name this test', h('input', { type: 'text', value: picked.label, disabled: busy, placeholder: 'such as "thinking test, 8 images"', oninput: (e) => { picked.label = e.target.value; } })),
            h('p', { class: 't-meta' }, App.settings.model ? `Model: ${App.settings.model} · ${App.settings.requests_at_once || 4} at once` : 'No model chosen yet: pick one in Candy Shop (Connect).'),
            h('div', { class: 'card-foot' }, go, running() ? stopButton() : null, h('button', { class: 'quiet', onclick: showRequest }, 'Exact request')));
    }

    // The tagging-system test: Classic and Hybrid B, each with a prompt, on the same images, hints and seeds.
    function systemsRunCard() {
        const set = inTest(), busy = running();
        const modes = sysPicked.hints === 'both' ? 2 : 1;
        const seeds = sysPicked.seeds.split(/[\s,]+/).filter(Boolean);
        const total = sysPicked.arms.length * set.length * seeds.length * modes;
        const pinned = page.images.filter((i) => i.pinned).length;
        const has = (system) => sysPicked.arms.some((a) => a.system === system);
        const hybrid = has('hybrid-b'), classic = has('classic');
        const unread = set.filter((i) => !i.scored).length, untagged = set.filter((i) => !i.tags).length, reviewed = set.filter((i) => i.saved_review).length;
        const promptsFor = (system) => book.recipes.filter((r) => r.step === (system === 'classic' ? 'tags' : 'audit'));
        const twice = sysPicked.arms.some((a, n) => sysPicked.arms.some((o, m) => m < n && o.system === a.system && o.recipe === a.recipe));
        const armRow = (arm, n) => h('div', { class: 'taste-arm taste-sysarm' },
            h('select', { 'aria-label': `Arm ${n + 1}: the tagging system`, disabled: busy, onchange: (e) => { arm.system = e.target.value; arm.recipe = ''; renderLeft(); } },
                SYSTEMS.map(([id, name]) => h('option', { value: id, selected: id === arm.system }, name))),
            h('select', { 'aria-label': `Arm ${n + 1}: the prompt`, disabled: busy, onchange: (e) => { arm.recipe = e.target.value; renderLeft(); } },
                h('option', { value: '', selected: !arm.recipe }, 'Dataset\'s prompt'),
                promptsFor(arm.system).map((r) => h('option', { value: r.id, selected: r.id === arm.recipe }, `${r.name}${r.edited ? ' · edited' : ''}`))),
            h('button', { class: 'ghost small icon', title: 'Remove this arm', 'aria-label': `Remove arm ${n + 1}`, disabled: busy || sysPicked.arms.length < 2,
                onclick: () => { sysPicked.arms.splice(n, 1); renderLeft(); } }, '✕'));
        const go = h('button', { disabled: busy || !sysPicked.arms.length || twice || !set.length, onclick: (e) => act(e.target, async () => {
            live.clear();
            const started = await api('/api/trials/start', 'POST', { kind: 'tagging', label: picked.label, arms: sysPicked.arms, images: picked.images,
                hints: sysPicked.hints, seeds, limit: picked.limit });
            page = started;
            watch();
            openTrial = started.trial_id;
            shownHints = null;
            render();
        }) }, busy ? 'Running…' : `Run the test (${total} tag lists)`);
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Take a Bite', h('span', { class: 't-plain' }, 'run a test'))),
            whatField(busy),
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Each arm makes its tag list for the same images; one arm alone is fine. Nothing changes in Label Maker (Tags) or in any tag file: the results stay in the test.'),
            field('Arms', h('div', null, sysPicked.arms.map(armRow),
                h('button', { class: 'ghost small', disabled: busy || sysPicked.arms.length >= 6, onclick: () => { sysPicked.arms.push({ system: 'hybrid-b', recipe: '' }); renderLeft(); } }, 'Add an arm')),
                { plain: 'a tagging system, and the prompt the model gets', help: 'One to six. One alone just shows what that system does; two or more are compared side by side. "Dataset\'s prompt" is the one picked in Label Maker (Tags). To compare two wordings, add the same system twice with different prompts; make the second prompt by duplicating one in Recipe Box (Prompts). The hybrid thresholds are the ones set in Label Maker; a copy is kept with the test.' }),
            twice ? notice('warn', 'Two arms are the same system with the same prompt.', 'Change one of them, or remove it.') : null,
            h('details', { style: 'margin-bottom:12px', keep: 'taste-systems-about' }, h('summary', { class: 't-help' }, 'What the two systems do'),
                h('ul', { class: 't-help', style: 'margin:8px 0 0 16px' }, SYSTEMS.map(([, name, about]) => h('li', null, h('b', null, name), `: ${about}`)))),
            hybrid && !page.hybrid_installed && unread ? notice('warn', 'The hybrid taggers need PyTorch, an extra install.',
                'Close the app, run install-taggers.bat in the app folder, and start it again.') : null,
            hybrid && unread && page.hybrid_installed ? notice('info', `${plural(unread, 'image')} will be read by the three taggers first.`,
                'That happens once per image and is kept, so the next test and Label Maker reuse it. The first run also downloads the taggers.') : null,
            classic && reviewed ? notice('warn', `${plural(reviewed, 'tag file')} ${reviewed === 1 ? 'holds' : 'hold'} a reviewed list you saved.`,
                'Classic starts from the tag file. For those images it would check a list that was already cleaned up, not the Classic tagger\'s own output, which flatters Classic. For a fair test, run the Classic tagger on them again in Label Maker (Tags) first. The export names them.') : null,
            classic && untagged ? notice('warn', `${plural(untagged, 'image')} ${untagged === 1 ? 'has' : 'have'} no tag file.`,
                'Classic starts from the tag file, so for those it has nothing to check. Run the tagger in Label Maker (Tags) first for a fair comparison.') : null,
            field('Images', segmented([['all', `Every image (${page.images.length})`], ['pins', `Pinned (${pinned})`]], picked.images, (value) => { picked.images = value; renderLeft(); }, { label: 'Images', disabled: busy })),
            field('Hints', segmented([['with', 'With'], ['without', 'Without'], ['both', 'Both']], sysPicked.hints, (value) => { sysPicked.hints = value; renderLeft(); }, { label: 'Hints', disabled: busy }),
                { help: 'With: each image\'s hint and the dataset hint are sent as true, as in Label Maker.' }),
            h('div', { class: 'fields' },
                field('Seeds', h('input', { type: 'text', value: sysPicked.seeds, disabled: busy, onchange: (e) => { sysPicked.seeds = e.target.value; renderLeft(); } }), { help: 'One list per seed.' }),
                field('Time limit', h('div', { class: 'with-unit' }, h('input', { type: 'number', class: 'narrow', min: 30, max: 3600, value: picked.limit, disabled: busy, onchange: (e) => { picked.limit = Number(e.target.value) || 600; } }), h('span', null, 'seconds')),
                    { help: 'For each request.' })),
            field('Name this test', h('input', { type: 'text', value: picked.label, disabled: busy, placeholder: 'such as "Classic against both hybrids, 16 images"', oninput: (e) => { picked.label = e.target.value; } })),
            h('p', { class: 't-meta' }, App.settings.model ? `Model: ${App.settings.model} · thinking ${App.settings.tag_thinking_check === false ? 'off' : 'on'} for every system (set in Label Maker) · ${App.settings.requests_at_once || 4} at once` : 'No model chosen yet: pick one in Candy Shop (Connect).'),
            (App.settings.requests_at_once || 4) > 1 ? h('p', { class: 't-meta' }, 'The model seconds are timed with several requests running at once, so they run long. For a clean speed number, set "Requests at once" to 1 in Candy Shop (Connect) for that test.') : null,
            h('div', { class: 'card-foot' }, go, busy ? stopButton() : null));
    }


    // --- Your own tags: trying the list and its meanings -----------------------
    function ownRunCard() {
        const busy = running();
        const styles = ownPicked.which === 'style';
        if (ownPicked.list === null) ownPicked.list = (styles ? page.style_tags : page.own_tags) || '';
        const prompts = book.recipes.filter((r) => r.step === (styles ? 'styletags' : 'owntags'));
        if (!ownPicked.arms.size || ![...ownPicked.arms].every((id) => prompts.some((r) => r.id === id))) ownPicked.arms = new Set([(prompts[0] || {}).id].filter(Boolean));
        const set = inTest();
        const seeds = ownPicked.seeds.split(/[\s,]+/).filter(Boolean);
        const lines = ownPicked.list.split('\n').filter((l) => l.trim()).length;
        const total = ownPicked.arms.size * set.length * seeds.length;
        const pinned = page.images.filter((i) => i.pinned).length;
        const go = h('button', { disabled: busy || !lines || !set.length || !seeds.length || !App.settings.model, onclick: (e) => act(e.target, async () => {
            live.clear();
            const started = await api('/api/trials/start', 'POST', { kind: 'owntags', list: ownPicked.which, label: picked.label, own_tags: ownPicked.list, arms: [...ownPicked.arms], seeds,
                thinking: ownPicked.thinking, images: picked.images, limit: picked.limit });
            page = started;
            watch();
            openTrial = started.trial_id;
            shownHints = null;
            render();
        }) }, busy ? 'Running…' : `Run the test (${total} answers)`);
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Your own tags and styles', h('span', { class: 't-plain' }, 'does the model place them right?'))),
            whatField(busy),
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Try your own tags or the style tags, with their meanings, on a few images before using them in Label Maker (Tags). Each seed is one request, so you see how steady the answer is. No review and no tag file is changed.'),
            field('Which list', segmented([['own', 'Your own tags'], ['style', 'Styles']], ownPicked.which, (value) => { ownPicked.which = value; ownPicked.list = null; ownPicked.arms = new Set(); renderLeft(); }, { label: 'Which list', disabled: busy }),
                { help: 'The two lists are asked apart, each with its own prompt, as in Label Maker.' }),
            field('Tags to try', h('textarea', { rows: 5, value: ownPicked.list, disabled: busy, spellcheck: 'true', placeholder: styles ? 'flat color: flat fills of color with little or no shading or gradients.' : 'horn eyebrows: small horns or spikes where the eyebrows would be',
                oninput: (e) => { ownPicked.list = e.target.value; }, onchange: () => renderLeft() }),
                { plain: 'one per line, "tag: what it means"', help: 'It starts as the list from Label Maker. Changes here are only for this test; copy a wording that works back into Label Maker.' }),
            prompts.length > 1 ? field('Prompts', h('div', { class: 'stack' }, prompts.map((r) => choice('checkbox', `${r.name}${r.edited ? ' · edited' : ''}`, { checked: ownPicked.arms.has(r.id), disabled: busy,
                onchange: (e) => { if (e.target.checked) ownPicked.arms.add(r.id); else ownPicked.arms.delete(r.id); renderLeft(); } }))), { help: 'Each prompt is an arm on the same images and seeds.' }) : null,
            field('Images', segmented([['all', `Every image (${page.images.length})`], ['pins', `Pinned (${pinned})`]], picked.images, (value) => { picked.images = value; renderLeft(); }, { label: 'Images', disabled: busy }),
                { help: 'Pin images where you know the answer, including some that lack a feature: those are the ones worth testing.' }),
            h('div', { class: 'fields' },
                field('Seeds', h('input', { type: 'text', value: ownPicked.seeds, disabled: busy, onchange: (e) => { ownPicked.seeds = e.target.value; renderLeft(); } }), { help: 'One answer per seed.' }),
                field('Time limit', h('div', { class: 'with-unit' }, h('input', { type: 'number', class: 'narrow', min: 30, max: 3600, value: picked.limit, disabled: busy, onchange: (e) => { picked.limit = Number(e.target.value) || 600; } }), h('span', null, 'seconds')))),
            choice('checkbox', 'Thinking on', { checked: ownPicked.thinking, disabled: busy, onchange: (e) => { ownPicked.thinking = e.target.checked; } }),
            field('Name this test', h('input', { type: 'text', value: picked.label, disabled: busy, placeholder: 'such as "tail meaning, second wording"', oninput: (e) => { picked.label = e.target.value; } })),
            h('p', { class: 't-meta' }, `Model: ${App.settings.model || 'none chosen'} · ${App.settings.requests_at_once || 4} at once · the audit's temperature and thinking room`),
            h('div', { class: 'card-foot' }, go, busy ? stopButton() : null));
    }

    function ownResultsCard(d) {
        const zero = (n) => n || h('span', { class: 'muted' }, '0');
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' },
                h('h2', null, 'Results', h('span', { class: 't-plain' }, d.label)),
                h('div', { class: 'row' },
                    h('a', { href: `/api/trials/${d.id}/export`, title: 'One page to read, or to hand to another model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                    h('a', { href: `/api/trials/${d.id}/export?format=json`, title: 'The same test with every request and reply' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')))),
            h('p', { class: 't-meta', style: 'margin-bottom:8px' }, `${d.list === 'style' ? 'Styles' : 'Your own tags'} · ${d.model} · seeds ${d.seeds.join(', ')} · ${d.count} answers · Label Maker asks ${d.votes_in_use === 1 ? 'once' : `${d.votes_in_use} times`} per image and takes the majority`),
            h('div', { class: 'table-wrap' }, h('table', null,
                h('thead', null, h('tr', null, d.arms.length > 1 ? h('th', null, 'Prompt') : null, h('th', null, 'Tag'), h('th', { class: 'num' }, 'Images'),
                    h('th', { class: 'num', title: 'Every seed said the image shows it' }, 'Present on every seed'), h('th', { class: 'num', title: 'No seed said the image shows it' }, 'Present on none'),
                    h('th', { class: 'num', title: 'Some seeds said present and some absent: the model is unsure on these images' }, 'Seeds disagree'))),
                h('tbody', null, d.summary.map((s) => h('tr', null, d.arms.length > 1 ? h('td', null, s.name) : null, h('td', { title: s.meaning }, s.tag), h('td', { class: 'num' }, s.images),
                    h('td', { class: 'num' }, zero(s.always)), h('td', { class: 'num' }, zero(s.never)), h('td', { class: 'num' }, zero(s.split))))))),
            h('p', { class: 't-help', style: 'margin-top:8px' }, 'How to read it. Go through the images and see whether each tag sits where it should. A tag the seeds disagree on is one the model is unsure of there: say more exactly what to look for in its meaning, and run again. The app does not judge whether an answer is right.'),
            d.images.map((block) => h('div', { class: 'taste-grid', style: 'grid-template-columns:96px minmax(0, 1fr)' },
                h('div', null,
                    h('img', { src: thumbUrl(block.image_id), loading: 'lazy', style: 'cursor:zoom-in', title: 'Click to see the image at full size', onclick: () => viewImage(block.image_id, block.rel), ...pictureSize(block.image_id) }),
                    h('div', { class: 'hint', style: 'word-break:break-all' }, block.rel),
                    block.note ? h('p', { class: 'hint' }, h('b', null, 'Hint: '), block.note) : null),
                h('div', null, d.arms.filter((a) => block.cells[a.id]).map((a) => {
                    const asked = block.asked[a.id], steady = block.steady[a.id], cells = [...block.cells[a.id]].sort((x, y) => x.seed - y.seed);
                    return h('div', { class: 'taste-result' },
                        h('div', { class: 'spread' }, h('b', null, d.arms.length > 1 ? a.name : 'The model\'s answers'), h('span', { class: 't-meta' }, `${asked} of ${cells.length} answers read`)),
                        h('div', { class: 'chips', style: 'margin:8px 0' }, d.items.map((item) => {
                            const n = steady[item.tag];
                            return n === asked && asked ? chip('ok', `${item.tag} · every seed`, { title: item.meaning })
                                : n === 0 ? tag(`${item.tag} · no seed`, { class: 'taste-below', title: item.meaning })
                                    : chip('warn', `${item.tag} · ${n} of ${asked}`, { title: `The seeds disagree. ${item.meaning}` });
                        })),
                        cells.map((c) => h('details', { keep: `own-${d.id}-${block.image_id}-${a.id}-${c.seed}` },
                            h('summary', { class: 'hint' }, `Seed ${c.seed}: ${c.error ? 'needs a look' : `present: ${c.present.join(', ') || 'none'}`} · ${c.seconds} s`),
                            c.error ? notice('warn', c.error) : null,
                            h('pre', { class: 'payload' }, c.check.reply || '(no reply)'),
                            c.check.reasoning ? h('details', { class: 'taste-think' }, h('summary', null, 'Thinking'), h('pre', null, c.check.reasoning)) : null,
                            h('button', { class: 'ghost small', onclick: () => requestOverlay(`${a.name}, ${block.rel}, seed ${c.seed}`, c.check.request, c.check.message || '') }, 'Request'))));
                })))));
    }

    // --- Bad Apples: the caption check ---------------------------------------
    const APPLE_METHODS = [
        ['code', 'A: cross-checks', 'Code compares each caption with its tags: gaze, framing, eye and hair color, clothing color, things left out. No model is asked, so it takes no time.'],
        ['critic', 'B: critic', 'A second model is shown the image, your hints and the caption, no tags, and lists what the image contradicts.'],
        ['both', 'A + B: cross-checks and critic with tags', 'The cross-checks, and the critic is also given the tags as leads to check against the image.']];
    const appleKind = APPLE_KIND, VERDICTS = APPLE_VERDICTS;

    function applesRunCard() {
        const busy = running();
        const tests = page.caption_tests || [];
        if (applePicked.source !== 'files' && !tests.some((t) => String(t.id) === applePicked.source)) applePicked.source = 'files';
        const test = tests.find((t) => String(t.id) === applePicked.source);
        if (test && !test.arms.some((a) => a.id === applePicked.sourceArm)) applePicked.sourceArm = test.arms[0].id;
        const prompts = book.recipes.filter((r) => r.step === 'critic');
        if (!prompts.some((r) => r.id === applePicked.recipe)) applePicked.recipe = (prompts[0] || {}).id || '';
        const set = inTest(), captioned = set.filter((i) => i.captioned).length;
        const pinned = page.images.filter((i) => i.pinned).length;
        const asks = applePicked.methods.has('critic') || applePicked.methods.has('both');
        const critic = App.settings.critic_model || '';
        const methods = APPLE_METHODS.filter(([id]) => applePicked.methods.has(id)).map(([id]) => id);
        const nothing = applePicked.source === 'files' && !captioned;
        const go = h('button', { disabled: busy || !methods.length || nothing || (asks && !critic && !App.settings.model), onclick: (e) => act(e.target, async () => {
            live.clear();
            const started = await api('/api/trials/start', 'POST', { kind: 'apples', label: picked.label, methods, source: applePicked.source,
                source_arm: applePicked.sourceArm, recipe: applePicked.recipe, thinking: applePicked.thinking, images: picked.images, limit: picked.limit });
            page = started;
            watch();
            openTrial = started.trial_id;
            shownHints = null;
            render();
        }) }, busy ? 'Running…' : applePicked.source === 'files' ? `Check the captions (${captioned * methods.length} checks)` : 'Check the captions');
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Bad Apples', h('span', { class: 't-plain' }, 'find the captions with mistakes'))),
            whatField(busy),
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'This runs after the captions are written. Each method goes over the same captions and flags the ones worth reading first. It only flags: no caption, tag file or anything in Candy Factory (Run) is changed.'),
            field('Captions to check', h('select', { disabled: busy, onchange: (e) => { applePicked.source = e.target.value; renderLeft(); } },
                h('option', { value: 'files', selected: applePicked.source === 'files' }, `The caption files in this folder (${captioned})`),
                tests.map((t) => h('option', { value: String(t.id), selected: String(t.id) === applePicked.source }, `Caption test: ${t.label}`))),
                { help: 'The caption files are what Candy Factory (Run) wrote. A caption test is one you ran here under "Captions".' }),
            test ? field('Recipe', h('select', { disabled: busy, onchange: (e) => { applePicked.sourceArm = e.target.value; } },
                test.arms.map((a) => h('option', { value: a.id, selected: a.id === applePicked.sourceArm }, a.name))),
                { plain: 'whose captions', help: 'Every seed and hint setting of that recipe in the test is checked.' }) : null,
            nothing ? notice('warn', 'None of these images has a caption file yet.', 'Write captions in Candy Factory (Run) first, or pick a caption test above.') : null,
            field('Methods', h('div', { class: 'stack' }, APPLE_METHODS.map(([id, name, about]) => choice('checkbox', name, { checked: applePicked.methods.has(id), disabled: busy, help: about,
                onchange: (e) => { if (e.target.checked) applePicked.methods.add(id); else applePicked.methods.delete(id); renderLeft(); } }))),
                { help: 'A + B is the one to use: in the owner\'s tests it flagged only captions with real mistakes and ran faster than B alone. Tick the others to see them side by side on the same captions.' }),
            asks ? field('Critic prompt', h('select', { disabled: busy, onchange: (e) => { applePicked.recipe = e.target.value; } },
                prompts.map((r) => h('option', { value: r.id, selected: r.id === applePicked.recipe }, `${r.name}${r.edited ? ' · edited' : ''}`))),
                { help: 'Edit it, or make a copy, in Recipe Box (Prompts).' }) : null,
            asks ? choice('checkbox', 'Thinking on for the critic', { checked: applePicked.thinking, disabled: busy, help: 'Slower. Turn it off if the critic model has no thinking, or runs out of room before its answer.',
                onchange: (e) => { applePicked.thinking = e.target.checked; } }) : null,
            asks && !critic ? notice('warn', 'The critic is the model that wrote the captions.',
                'It tends to agree with its own misreadings. Pick a model from another family under "Caption critic" in Candy Shop (Connect), and load it in your model server.') : null,
            field('Images', segmented([['all', `Every image (${page.images.length})`], ['pins', `Pinned (${pinned})`]], picked.images, (value) => { picked.images = value; renderLeft(); }, { label: 'Images', disabled: busy })),
            h('div', { class: 'fields' },
                field('Time limit', h('div', { class: 'with-unit' }, h('input', { type: 'number', class: 'narrow', min: 30, max: 3600, value: picked.limit, disabled: busy, onchange: (e) => { picked.limit = Number(e.target.value) || 600; } }), h('span', null, 'seconds')),
                    { help: 'For each request to the critic.' })),
            field('Name this test', h('input', { type: 'text', value: picked.label, disabled: busy, placeholder: 'such as "critic on the 16 two-step captions"', oninput: (e) => { picked.label = e.target.value; } })),
            h('p', { class: 't-meta' }, asks ? `Critic model: ${critic || `${App.settings.model || 'none chosen'} (the caption model)`} · ${App.settings.requests_at_once || 4} at once · model settings from Candy Shop (Connect)` : 'No model is asked.'),
            h('div', { class: 'card-foot' }, go, busy ? stopButton() : null));
    }

    function stopButton() {
        return h('button', { class: 'quiet', disabled: page.job.stopping, onclick: (e) => act(e.target, async () => { page = await api('/api/trials/stop', 'POST'); refreshLive(); e.target.textContent = 'Stopping after the requests in flight…'; }) },
            page.job.stopping ? 'Stopping after the requests in flight…' : 'Cancel');
    }

    // The tagger's threshold lists: worked out from what the tagger recorded, so nothing runs.
    function levelsRunCard() {
        const pinned = page.images.filter((i) => i.pinned).length;
        const q = `images=${picked.images}`;
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Take a Bite', h('span', { class: 't-plain' }, 'run a test'))),
            whatField(running()),
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Each image\'s tags at the tagger\'s other thresholds: general tags at 35 to 75%, character tags at 50 to 80%. They come from how sure the tagger was when it tagged, so nothing is tagged again, no model is needed and no tag file changes. Your never list and ticked Leave-Out Jars apply.'),
            field('Images', segmented([['all', `Every image (${page.images.length})`], ['pins', `Pinned (${pinned})`]], picked.images, (value) => { picked.images = value; renderLeft(); refreshResults(); }, { label: 'Images' })),
            h('div', { class: 'card-foot' },
                h('a', { href: `/api/thresholds/export?${q}`, title: 'Every image\'s lists, for you or your scoring model to judge which tags were true' }, h('button', { tabindex: -1 }, 'Export (.md)')),
                h('a', { href: `/api/thresholds/export?${q}&format=json`, title: 'The same, with every confidence' }, h('button', { class: 'quiet', tabindex: -1 }, 'Full (.json)'))));
    }

    // One small box per caption being written. The thinking box keeps its open or closed state between updates.
    const thinkingOpen = new Map();
    function flightBox(card) {
        const think = card.thinking ? h('details', { class: 'taste-think', open: thinkingOpen.has(card.order) ? thinkingOpen.get(card.order) : !card.text,
            ontoggle: (e) => thinkingOpen.set(card.order, e.target.open) },
            h('summary', null, 'Thinking', h('span', { class: 'plain' }, page.job.kind === 'caption' || !page.job.kind ? 'not part of the caption' : 'not part of the reply')), h('pre', null, card.thinking.slice(-1500))) : null;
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
                    h('span', null, job.step ? `${job.step} · ` : '', `${job.done} of ${job.total} ${job.kind === 'tags' ? 'tag checks' : job.kind === 'tagging' ? 'tag lists' : job.kind === 'apples' ? 'caption checks' : job.kind === 'owntags' ? 'answers' : 'captions'} done`, job.failed ? `, ${job.failed} need a look` : ''),
                    h('span', { class: 't-meta' }, job.stopping ? 'Stopping: the requests in flight finish, no new one starts.'
                        : cards.length ? `${cards.length} in flight now, up to ${job.at_once || 1} at once` : 'Getting ready…')),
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
                h('thead', null, h('tr', null, h('th', null, 'Test'), h('th', null, 'Arms'), h('th', { class: 'num' }, 'Images'), h('th', null, 'Hints'), h('th', { class: 'num' }, 'Results'), h('th'))),
                h('tbody', null, page.trials.map((t) => h('tr', { class: t.id === openTrial ? 'selected' : '', 'data-trial': t.id },
                    h('td', null, h('a', { href: '#', onclick: (e) => { e.preventDefault(); openTrial = t.id; shownHints = null; markOpenTest(); refreshResults(); } }, t.label),
                        h('div', { class: 't-meta' }, `${t.kind === 'tags' ? 'Tag check · ' : t.kind === 'tagging' ? 'Tagging systems · ' : t.kind === 'apples' ? 'Caption check · ' : t.kind === 'owntags' ? 'Your own tags · ' : ''}${new Date(t.created * 1000).toLocaleString()} · ${t.model || 'model not recorded'}`)),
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

    function resultCell(result, title) {
        const meta = [`seed ${result.seed}`, `${result.words} words`, result.sheet ? `${result.sheet.seconds} s fact sheet + ${result.seconds} s caption` : `${result.seconds} s`, result.thought ? 'thinking seen' : 'no thinking seen'];
        return h('div', { class: 'taste-result' + (result.error && !result.caption ? ' failed' : '') },
            h('div', { class: 'spread' },
                h('span', { class: 't-meta' }, meta.join(' · '),
                    result.shown ? ` · shown: ${result.shown.tags ? `tags: ${result.shown.tags}` : 'tags: none'}, hint: ${result.shown.hint ? 'yes' : 'no'}` : ''),
                h('span', null,
                    result.same_text ? chip('warn', 'same text for every seed', { title: 'Both seeds gave word-for-word the same caption. Either the seed did not reach the model, or the answer is very settled.' }) : null,
                    h('button', { class: 'ghost small', onclick: () => requestOverlay(title, result.request || {}, result.message || '', result.sheet || null) }, 'Request'))),
            result.caption ? h('p', null, markFlags(result.caption, result.flags || [])) : null,
            result.sheet && result.sheet.text ? h('details', { keep: `taste-sheet-${title}` }, h('summary', { class: 'hint' }, 'Fact sheet (step 1)'), h('pre', { class: 'payload' }, result.sheet.text)) : null,
            (result.flags || []).length ? h('p', { class: 't-help taste-flags' }, chip('warn', 'code checks'), ' ', result.flag_line, '. Flags only: the caption is as the model wrote it.') : null,
            result.error ? notice('error', result.error) : null,
            result.partial ? h('details', null, h('summary', { class: 'hint' }, 'What it had written when it was stopped'), h('p', { class: 'hint' }, result.partial)) : null,
            result.thinking ? h('details', { class: 'taste-think' }, h('summary', null, 'Thinking'), h('pre', null, result.thinking)) : null);
    }

    async function resultsCard() {
        if (what === 'levels') return levelsCard();
        if (!openTrial) return null;
        const d = await api(`/api/trials/${openTrial}`);
        if (!d.hint_modes.includes(shownHints)) shownHints = d.hint_modes[0];
        if (d.kind === 'tags') return tagResultsCard(d);
        if (d.kind === 'tagging') return systemsResultsCard(d);
        if (d.kind === 'apples') return applesResultsCard(d);
        if (d.kind === 'owntags') return ownResultsCard(d);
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
            (d.warnings || []).map((w) => notice('warn', 'More than one change.', w)),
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

    // A tag-check test's results: what each arm's check did, then what the same tag notes did in each arm.
    const tagChips = (tags, kind, mark, title) => (tags || []).map((t) => chip(kind, mark === 's' ? h('s', null, t) : `${mark}${t}`, { title }));

    function tagCell(c, block, arm) {
        const check = c.check || {}, notes = c.notes_round;
        const meta = [`seed ${c.seed}`, `${c.seconds} s`, `check: thinking ${check.thought ? 'seen' : 'not seen'}`, notes ? `notes: thinking ${notes.thought ? 'seen' : 'not seen'}` : null].filter(Boolean);
        const empty = (list) => !(list || []).length;
        const byCheck = c.by_check || {};
        return h('div', { class: 'taste-result' + (c.error ? ' failed' : '') },
            h('div', { class: 'spread' },
                h('span', { class: 't-meta' }, meta.join(' · ')),
                h('span', null,
                    c.same_text ? chip('warn', 'same lists for every seed', { title: 'Every seed ended with the same lists. Either the seed did not reach the model, or the answer is very settled.' }) : null,
                    h('button', { class: 'ghost small', onclick: () => requestOverlay(`${arm.name}, ${block.rel}: the check`, check.request || {}, '') }, 'Check request'),
                    notes ? h('button', { class: 'ghost small', onclick: () => requestOverlay(`${arm.name}, ${block.rel}: the notes`, notes.request || {}, c.notes) }, 'Notes request') : null)),
            h('div', { class: 'tagrev-row' }, h('span', { class: 'tagrev-name', title: 'What the check changed' }, 'CHECK'),
                h('div', { class: 'chips' },
                    tagChips(byCheck.removed, 'bad', 's', 'Removed by the check'),
                    tagChips(byCheck.added, 'info', '+ ', 'Added by the check'),
                    (check.unsure || []).map((t) => tag(`? ${t}`, { title: 'Kept, but the model is unsure of it' })),
                    tagChips(check.unplaced, 'warn', '', 'Not placed by the model, so kept'),
                    empty(byCheck.removed) && empty(byCheck.added) && empty(check.unsure) && empty(check.unplaced) ? h('span', { class: 't-meta' }, 'kept every tag') : null)),
            c.by_notes ? h('div', { class: 'tagrev-row' }, h('span', { class: 'tagrev-name', title: 'What the reply to your tag notes changed, against the check' }, 'NOTES'),
                h('div', { class: 'chips' },
                    tagChips(c.by_notes.added, 'ok', 'added ', 'Added by the notes'),
                    tagChips(c.by_notes.removed, 'bad', 'removed ', 'Removed by the notes'),
                    empty(c.by_notes.added) && empty(c.by_notes.removed) ? chip('warn', 'changed nothing') : null)) : null,
            c.notes_skipped ? h('p', { class: 't-help' }, c.notes_skipped) : null,
            [...(check.problems || []), ...((notes || {}).problems || [])].length ? h('p', { class: 't-help' }, 'What the app did with the replies: ', [...(check.problems || []), ...((notes || {}).problems || [])].join(' ')) : null,
            c.error ? notice('error', c.error) : null,
            h('details', null, h('summary', { class: 'hint' }, 'The replies'),
                h('p', { class: 'hint' }, h('b', null, 'Check: ')), h('pre', { class: 'payload' }, check.reply || '(none)'),
                notes ? [h('p', { class: 'hint' }, h('b', null, 'Notes: ')), h('pre', { class: 'payload' }, notes.reply || '(none)')] : null,
                h('p', { class: 'hint' }, h('b', null, 'List after the check: '), (c.after_check || []).join(', ') || 'none'),
                c.after_notes ? h('p', { class: 'hint' }, h('b', null, 'List after the notes: '), c.after_notes.join(', ') || 'none') : null),
            check.thinking ? h('details', { class: 'taste-think' }, h('summary', null, 'Thinking in the check'), h('pre', null, check.thinking)) : null,
            notes && notes.thinking ? h('details', { class: 'taste-think' }, h('summary', null, 'Thinking in the notes'), h('pre', null, notes.thinking)) : null);
    }

    function tagResultsCard(d) {
        const columns = `120px repeat(${d.arms.length}, minmax(0, 1fr))`;
        const zero = (n) => n || h('span', { class: 'muted' }, '0');
        const surprise = d.summary.filter((s) => {
            const arm = d.arms.find((a) => a.id === s.arm) || { thinking: {} };
            return (arm.thinking.check ? s.thought_check < s.images : s.thought_check > 0) || (arm.thinking.notes ? s.thought_notes < s.notes_sent : s.thought_notes > 0);
        });
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' },
                h('h2', null, 'Results', h('span', { class: 't-plain' }, d.label)),
                h('div', { class: 'row' },
                    d.hint_modes.length > 1 ? segmented(d.hint_modes.map((m) => [m, m === 'with' ? 'With hints' : 'Without hints']), shownHints, (m) => { shownHints = m; refreshResults(); }, { label: 'Which results' })
                        : h('span', { class: 't-meta' }, d.hints === 'with' ? 'With hints' : 'Without hints'),
                    h('a', { href: `/api/trials/${d.id}/export`, title: 'One page to read, or to hand to another model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                    h('a', { href: `/api/trials/${d.id}/export?format=json`, title: 'The same test with every request, for a script or a model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')))),
            h('p', { class: 't-meta', style: 'margin-bottom:8px' }, `Tag check · ${d.model || 'model not recorded'} · seeds ${d.seeds.join(', ')} · ${d.count} results · ${d.state}. Tag notes: ${d.notes_from || 'none'}. Nothing here is scored.`),
            h('div', { class: 'table-wrap' }, h('table', null,
                h('thead', null, h('tr', null, h('th', null, 'Arm'), h('th', null, 'Hints'), h('th', { class: 'num' }, 'Images'), h('th', { class: 'num' }, 'Need a look'),
                    h('th', { class: 'num', title: 'Tags the check took out' }, 'Removed'), h('th', { class: 'num', title: 'Tags the check added' }, 'Added'),
                    h('th', { class: 'num', title: 'Kept, but the model is unsure' }, 'Unsure'), h('th', { class: 'num', title: 'Not placed by the model, so kept' }, 'Not placed'),
                    h('th', { class: 'num', title: 'Images whose tag notes were sent' }, 'Notes sent'), h('th', { class: 'num', title: 'Notes replies that changed no tag' }, 'Changed nothing'),
                    h('th', { class: 'num' }, 'Seconds each'), h('th', { class: 'num', title: 'In the check, and in the notes' }, 'Thinking seen'))),
                h('tbody', null, d.summary.map((s) => h('tr', null, h('td', null, s.name), h('td', null, s.hints ? 'with' : 'without'), h('td', { class: 'num' }, s.images), h('td', { class: 'num' }, zero(s.failed)),
                    h('td', { class: 'num' }, zero(s.removed)), h('td', { class: 'num' }, zero(s.added)), h('td', { class: 'num' }, zero(s.unsure)), h('td', { class: 'num' }, zero(s.unplaced)),
                    h('td', { class: 'num' }, `${s.notes_sent} of ${s.notes}`), h('td', { class: 'num' }, zero(s.notes_did_nothing)), h('td', { class: 'num' }, s.seconds),
                    h('td', { class: 'num' }, `${s.thought_check} of ${s.images}`, s.notes_sent ? ` · ${s.thought_notes} of ${s.notes_sent}` : '')))))),
            h('p', { class: 't-help', style: 'margin-top:8px' }, 'Every arm got the same tag notes, after its own first reply. Whether each correction was applied exactly, and nothing else changed, is for you or your scoring model to judge from the export.'),
            (d.warnings || []).map((w) => notice('warn', 'More than one change.', w)),
            surprise.length ? notice('warn', 'Thinking did not follow the arm in every request (see "Thinking seen").', 'The server may not take the app\'s thinking switch: click "Test connection" in Candy Shop (Connect).') : null,
            d.same_text ? notice('warn', `${plural(d.same_text, 'time')}, every seed ended with the same lists.`, 'Those are marked below.') : null,
            h('div', { class: 'taste-grid taste-head', style: `grid-template-columns:${columns}` }, h('span'), d.arms.map((a) => h('b', null, a.name))),
            d.images.map((block) => h('div', { class: 'taste-grid', style: `grid-template-columns:${columns}` },
                h('div', null,
                    h('img', { src: thumbUrl(block.image_id), loading: 'lazy', style: 'cursor:zoom-in', title: 'Click to see the image at full size', onclick: () => viewImage(block.image_id, block.rel), ...pictureSize(block.image_id) }),
                    h('div', { class: 'hint', style: 'word-break:break-all' }, block.rel),
                    h('details', null, h('summary', { class: 'hint' }, 'Tags, hint and notes'),
                        h('p', { class: 'hint' }, h('b', null, 'Tags: '), block.tags.join(', ') || 'none'),
                        block.held.length ? h('p', { class: 'hint' }, h('b', null, 'Never sent (trigger word): '), block.held.join(', ')) : null,
                        h('p', { class: 'hint' }, h('b', null, 'Hint: '), block.note || 'none'),
                        h('p', { class: 'hint' }, h('b', null, 'Tag notes: '), block.notes || 'none'))),
                d.arms.map((a) => h('div', null, (block.cells[`${shownHints}|${a.id}`] || []).map((c) => tagCell(c, block, a)),
                    (block.cells[`${shownHints}|${a.id}`] || []).length ? null : h('span', { class: 'hint' }, 'not run'))))));
    }

    // One image through one tagging system: its final list, with what only this system kept marked, and what
    // was removed, added and left out.
    function systemCell(c, block, arm, alone = false) {
        const only = new Set((c.only || []).map((t) => t.toLowerCase()));
        const names = { pixai: 'PixAI', canary: 'Canary', convnext: 'ConvNeXtV2' };
        const why = (t) => {
            const w = (c.by || {})[t] || (c.why || {})[t], v = (c.votes || {})[t] || {}, code = (c.route || {})[t];
            const scores = Object.keys(names).filter((m) => m in v).map((m) => `${names[m]} ${Math.round(v[m] * 100)}%`).join(', ');
            return w ? `${w[0].toUpperCase()}${w.slice(1)}${scores ? ` (${scores})` : ''}${code ? ` [${code}]` : ''}` : '';
        };
        const line = (name, items, title) => (items.length ? h('div', { class: 'taste-sys-line' }, h('span', { class: 'tagrev-name', title }, name), h('div', { class: 'chips' }, items)) : null);
        const check = c.check || {};
        const meta = [`seed ${c.seed}`, `${(c.final || []).length} tags`, c.asked ? `model ${c.seconds} s` : 'model not asked', arm.system === 'classic' ? null : `taggers ${c.tagger_seconds} s`,
            c.asked ? `thinking ${check.thought ? 'seen' : 'not seen'}` : null].filter(Boolean);
        return h('div', { class: 'taste-result' + (c.error ? ' failed' : '') },
            h('div', { class: 'spread' },
                h('span', { class: 't-meta' }, meta.join(' · ')),
                check.request ? h('button', { class: 'ghost small', onclick: () => requestOverlay(`${arm.name}, ${block.rel}`, check.request, ((check.request.messages || []).filter((m) => m.role === 'user').map((m) => (Array.isArray(m.content) ? m.content.filter((x) => x.type === 'text').map((x) => x.text).join('\n') : m.content))[0]) || '') }, 'Request') : null),
            c.error ? notice('error', c.error) : null,
            c.error && (c.final || []).length ? h('p', { class: 't-help' }, 'Left out of the "only here" comparison, because this result needs a look.') : null,
            !c.error && c.compared === false && !alone ? h('p', { class: 't-help' }, 'Nothing to compare with: the other systems need a look on this image.') : null,
            line('FINAL', (c.final || []).map((t) => (only.has(t.toLowerCase()) ? chip('info', t, { title: `Only this system kept it. ${why(t)}` }) : tag(t, { title: why(t) }))), 'The list this system hands to your review. Highlighted: no other system kept it.'),
            line('REMOVED', (c.removed || []).map((t) => chip('bad', h('s', null, t), { title: why(t) })), 'Taken out by the model, or by a rule'),
            line('ADDED', (c.added || []).map((t) => chip('ok', `+ ${t}`, { title: why(t) })), arm.system === 'classic' ? 'Added by the tag check' : 'Picked by the model from the fixed menus'),
            line('LEFT OUT', (c.dropped || []).map((d) => tag(d.tag, { class: 'taste-below', title: d.why })), 'Left out by code as weak lone tags, before the model'),
            line('RULED OUT', (c.filtered || []).map((f) => tag(f.tag, { class: 'taste-below', title: f.why })), 'Taken out by a rule before the vote: your never-write list, a Leave-Out Jar, or a kind you switched off'),
            line('UNSURE', (c.unsure || []).map((t) => tag(t)), 'Kept, but the model is unsure'),
            (c.problems || []).length ? h('p', { class: 't-help' }, c.problems.join(' ')) : null,
            check.reply ? h('details', null, h('summary', { class: 'hint' }, 'The model\'s reply'), h('pre', { class: 'payload' }, check.reply)) : null,
            check.reasoning ? h('details', { class: 'taste-think' }, h('summary', null, 'Thinking'), h('pre', null, check.reasoning)) : null);
    }

    function systemsResultsCard(d) {
        const columns = `96px repeat(${d.arms.length}, minmax(0, 1fr))`;
        const zero = (n) => n || h('span', { class: 'muted' }, '0');
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' },
                h('h2', null, 'Results', h('span', { class: 't-plain' }, d.label)),
                h('div', { class: 'row' },
                    d.hint_modes.length > 1 ? segmented(d.hint_modes.map((m) => [m, m === 'with' ? 'With hints' : 'Without hints']), shownHints, (m) => { shownHints = m; refreshResults(); }, { label: 'Which results' })
                        : h('span', { class: 't-meta' }, d.hints === 'with' ? 'With hints' : 'Without hints'),
                    h('a', { href: `/api/trials/${d.id}/export`, title: 'One page to read, or to hand to another model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                    h('a', { href: `/api/trials/${d.id}/export?format=json`, title: 'The same test with every request and every tagger\'s scores' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')))),
            h('p', { class: 't-meta', style: 'margin-bottom:8px' }, `Tagging systems · ${shownHints === 'with' ? 'with' : 'without'} hints shown · ${d.model || 'model not recorded'} · thinking ${(d.arms[0] || {}).thinking ? 'on' : 'off'} · seeds ${d.seeds.join(', ')} · ${d.count} results · ${d.state}. Nothing here is scored; export the test to hand it to your scoring model.`),
            d.classic_reviewed.length ? notice('warn', `Classic started from a reviewed list you had saved for ${plural(d.classic_reviewed.length, 'image')}, not from the tagger's own output.`, d.classic_reviewed.join(', ')) : null,
            d.thresholds ? h('details', { style: 'margin-bottom:8px', keep: 'taste-thresholds-used' }, h('summary', { class: 't-help' }, 'The hybrid thresholds this test ran with'),
                h('p', { class: 't-meta', style: 'margin-top:4px' }, Object.entries(d.thresholds).filter(([k]) => k !== 'keep_meta').map(([k, v]) => `${k} ${v}`).join(' · '), ` · kept without a vote: ${(d.thresholds.keep_meta || []).join(', ') || 'none'}`)) : null,
            h('div', { class: 'table-wrap' }, h('table', null,
                h('thead', null, h('tr', null, h('th', null, 'System'), h('th', { class: 'num', title: 'Tag lists made: one per image and seed' }, 'Lists'), h('th', { class: 'num' }, 'Need a look'),
                    h('th', { class: 'num', title: 'Tags in the final list, per image' }, 'Tags each'),
                    h('th', { class: 'num', title: 'Tags in the final list that no other system kept for the same image and seed, in all' }, 'Only here'),
                    h('th', { class: 'num', title: 'Kept without asking the model, per image' }, 'Agreed'),
                    h('th', { class: 'num', title: 'Sent to the model, per image' }, 'Sent'),
                    h('th', { class: 'num', title: 'Taken out by the model or a rule, in all' }, 'Removed'), h('th', { class: 'num', title: 'Added, in all' }, 'Added'),
                    h('th', { class: 'num', title: 'Left out by code as weak lone tags, in all' }, 'Left out'),
                    h('th', { class: 'num', title: 'Per image: the model request + the three taggers together' }, 'Seconds'))),
                h('tbody', null, d.summary.filter((s) => s.hints === (shownHints === 'with')).map((s) => h('tr', null, h('td', { style: 'white-space:nowrap' }, s.name), h('td', { class: 'num' }, s.images), h('td', { class: 'num' }, zero(s.failed)),
                    h('td', { class: 'num' }, s.tags), h('td', { class: 'num' }, zero(s.only)), h('td', { class: 'num' }, s.system === 'classic' ? '–' : s.agreed), h('td', { class: 'num' }, s.audited),
                    h('td', { class: 'num' }, zero(s.removed)), h('td', { class: 'num' }, zero(s.added)), h('td', { class: 'num' }, s.system === 'classic' ? '–' : zero(s.dropped)),
                    h('td', { class: 'num', title: s.system === 'classic' ? 'The model request' : 'The model request + the three taggers' }, s.system === 'classic' ? s.seconds : `${s.seconds} + ${s.tagger_seconds}`)))))),
            h('p', { class: 't-help', style: 'margin-top:8px' }, 'How to read it against your four measures. Recall gain: the highlighted "only here" tags that are true. False positives: tags in a final list that are wrong. ',
                'Over-pruning: true tags under REMOVED or LEFT OUT. Speed: the seconds column (model + taggers). Which tags are true is for you, or your scoring model, to judge. Classic\'s tagger time is not measured here, because its tag file already exists.'),
            h('div', { class: 'taste-grid taste-head', style: `grid-template-columns:${columns}` }, h('span'), d.arms.map((a) => h('b', { title: `${a.about}. Prompt: ${(a.recipe || {}).name || 'not recorded'}` }, a.name,
                (a.recipe || {}).name && !a.name.includes(a.recipe.name) ? h('span', { class: 't-plain' }, a.recipe.name) : null))),
            d.images.map((block) => h('div', { class: 'taste-grid', style: `grid-template-columns:${columns}` },
                h('div', null,
                    h('img', { src: thumbUrl(block.image_id), loading: 'lazy', style: 'cursor:zoom-in', title: 'Click to see the image at full size', onclick: () => viewImage(block.image_id, block.rel), ...pictureSize(block.image_id) }),
                    h('div', { class: 'hint', style: 'word-break:break-all' }, block.rel),
                    block.note ? h('p', { class: 'hint' }, h('b', null, 'Hint: '), block.note) : null),
                d.arms.map((a) => h('div', null, (block.cells[`${shownHints}|${a.id}`] || []).map((c) => systemCell(c, block, a, d.arms.length < 2)),
                    (block.cells[`${shownHints}|${a.id}`] || []).length ? null : h('span', { class: 'hint' }, 'not run'))))));
    }

    function appleCell(c, block, arm) {
        const check = c.check || {};
        const [kind, word] = VERDICTS[c.verdict] || VERDICTS.clean;
        return h('div', { class: 'taste-result' + (c.error ? ' failed' : '') },
            h('div', { class: 'spread' },
                h('span', null, h('b', null, arm.name), ' ', chip(kind, word)),
                h('span', { class: 'row' },
                    h('span', { class: 't-meta' }, c.asked ? `${c.seconds} s · thinking ${check.thought ? 'seen' : 'not seen'}` : 'no model asked'),
                    check.request ? h('button', { class: 'ghost small', onclick: () => requestOverlay(`${arm.name}, ${block.rel}`, check.request, check.message || '') }, 'Request') : null)),
            c.error ? notice('error', c.error) : null,
            (c.flags || []).map((f) => h('p', null,
                chip(f.severity === 'high' ? 'bad' : 'warn', `${f.severity} · ${appleKind(f.kind)}`, { title: f.source === 'code' ? 'Found by code: the caption and a tag disagree. Either one may be the mistake.' : 'Reported by the critic model' }), ' ',
                f.source === 'critic' && f.quote ? h('q', null, f.quote) : null, f.source === 'critic' && f.quote ? ' ' : null, f.why,
                f.loose ? h('span', { class: 't-meta' }, ' The quoted words are not in the caption, so this was made low.') : null,
                f.sheet ? h('span', { class: 't-meta' }, ` ${f.sheet}`) : null)),
            !c.error && !(c.flags || []).length ? h('p', { class: 't-help' }, c.asked ? 'The critic reported nothing.' : 'Nothing disagrees with the tags.') : null,
            check.reply ? h('details', null, h('summary', { class: 'hint' }, 'The critic\'s reply'), h('pre', { class: 'payload' }, check.reply)) : null,
            check.reasoning ? h('details', { class: 'taste-think' }, h('summary', null, 'Thinking'), h('pre', null, check.reasoning)) : null);
    }

    function applesResultsCard(d) {
        const zero = (n) => n || h('span', { class: 'muted' }, '0');
        const source = d.source || {};
        const worst = (block) => block[`worst_${shownHints}`] || 'clean';
        const shown = d.images.filter((block) => Object.keys(block.captions).some((k) => k.startsWith(`${shownHints}|`)))
            .filter((block) => applePicked.show === 'all' || worst(block) === applePicked.show);
        const count = (v) => d.images.filter((block) => Object.keys(block.captions).some((k) => k.startsWith(`${shownHints}|`)) && worst(block) === v).length;
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' },
                h('h2', null, 'Results', h('span', { class: 't-plain' }, d.label)),
                h('div', { class: 'row' },
                    d.hint_modes.length > 1 ? segmented(d.hint_modes.map((m) => [m, m === 'with' ? 'With hints' : 'Without hints']), shownHints, (m) => { shownHints = m; refreshResults(); }, { label: 'Which results' }) : null,
                    h('a', { href: `/api/trials/${d.id}/export`, title: 'One page to read, or to hand to another model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                    h('a', { href: `/api/trials/${d.id}/export?format=json`, title: 'The same test with every request and reply' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')))),
            h('p', { class: 't-meta', style: 'margin-bottom:8px' }, `Bad Apples (caption check) · captions from ${source.label || 'not recorded'}${source.arm ? `, recipe "${source.arm}"` : ''} · ${d.model ? `critic: ${d.model}` : 'no model asked'}${d.recipe.name ? ` · prompt: ${d.recipe.name}` : ''} · ${d.count} checks`),
            d.same_model ? notice('warn', 'The critic was the model that wrote the captions.', 'It tends to agree with its own misreadings, so a quiet result means less here.') : null,
            h('div', { class: 'table-wrap' }, h('table', null,
                h('thead', null, h('tr', null, h('th', null, 'Method'), h('th', { class: 'num' }, 'Captions'),
                    h('th', { class: 'num', title: 'At least one high flag' }, 'Flagged'), h('th', { class: 'num', title: 'Only low flags' }, 'Worth a glance'),
                    h('th', { class: 'num' }, 'Clean'), h('th', { class: 'num', title: 'The critic\'s reply could not be used' }, 'Need a look'),
                    h('th', { class: 'num' }, 'High flags'), h('th', { class: 'num' }, 'Low flags'), h('th', { class: 'num', title: 'Per caption, for the critic request' }, 'Seconds'))),
                h('tbody', null, d.summary.filter((s) => s.hints === (shownHints === 'with')).map((s) => h('tr', null, h('td', null, s.name), h('td', { class: 'num' }, s.captions),
                    h('td', { class: 'num' }, zero(s.flagged)), h('td', { class: 'num' }, zero(s.glance)), h('td', { class: 'num' }, zero(s.clean)), h('td', { class: 'num' }, zero(s.failed)),
                    h('td', { class: 'num' }, zero(s.high)), h('td', { class: 'num' }, zero(s.low)), h('td', { class: 'num' }, s.arm === 'code' ? '–' : s.seconds)))))),
            h('p', { class: 't-help', style: 'margin-top:8px' }, 'How to read it. A method is good when it flags the captions that really have a mistake and stays quiet on the rest. ',
                'Compare its flagged list with the captions your scoring model marked wrong: how many of the bad ones it caught, and how many flagged ones were fine. A flag from the cross-checks means the caption and a tag disagree; either may be the mistake. The app does not judge whether a flag is right.'),
            h('div', { class: 'row', style: 'margin:12px 0 4px' }, segmented([['all', `All (${d.images.length})`], ['flagged', `Flagged (${count('flagged')})`], ['glance', `Worth a glance (${count('glance')})`], ['clean', `Clean (${count('clean')})`]],
                applePicked.show, (v) => { applePicked.show = v; refreshResults(); }, { label: 'Which captions' }),
                h('span', { class: 't-meta' }, 'by the strongest flag from any method')),
            shown.length ? null : h('p', { class: 't-help' }, 'No captions in this group.'),
            shown.map((block) => h('div', { class: 'taste-grid', style: 'grid-template-columns:96px minmax(0, 1fr)' },
                h('div', null,
                    h('img', { src: thumbUrl(block.image_id), loading: 'lazy', style: 'cursor:zoom-in', title: 'Click to see the image at full size', onclick: () => viewImage(block.image_id, block.rel), ...pictureSize(block.image_id) }),
                    h('div', { class: 'hint', style: 'word-break:break-all' }, block.rel),
                    block.note ? h('p', { class: 'hint' }, h('b', null, 'Hint: '), block.note) : null),
                h('div', null, Object.entries(block.captions).filter(([k]) => k.startsWith(`${shownHints}|`)).map(([key, cap]) => h('div', { style: 'margin-bottom:12px' },
                    h('p', { class: 't-meta' }, [d.seeds.length > 1 ? `seed ${cap.seed}` : null, `${cap.words} words`, cap.votes ? null : 'no tagger votes for this image, so "left out" was not checked'].filter(Boolean).join(' · ')),
                    h('p', { style: 'margin:4px 0 8px; line-height:1.6' }, cap.caption),
                    h('details', { style: 'margin-bottom:8px', keep: `apples-given-${block.image_id}-${key}` }, h('summary', { class: 'hint' }, cap.sheet ? 'Tags and fact sheet' : 'Tags'),
                        h('p', { class: 'hint' }, cap.tags || '(no tags)'), cap.sheet ? h('pre', { class: 'payload' }, cap.sheet) : null),
                    d.arms.map((a) => (block.cells[`${shownHints}|${a.id}`] || []).filter((c) => c.seed === cap.seed).map((c) => appleCell(c, block, a)))))))));
    }

    // The threshold lists: each image's tags grouped by the level they drop out at.
    const pct = (level) => `${Math.round(level * 100)}%`;
    function bands(tags, levels, now) {
        const groups = [];
        for (let n = levels.length - 1; n >= 0; n--) {
            const low = levels[n], high = levels[n + 1];
            const mine = tags.filter((t) => t.score >= low && (high === undefined || t.score < high));
            if (!mine.length) continue;
            groups.push(h('div', { class: 'tagrev-row' },
                h('span', { class: 'tagrev-name', title: high === undefined ? `Kept at every level` : `Dropped at ${pct(high)} and above` }, high === undefined ? `${pct(low)}+` : `${pct(low)}–${pct(high)}`),
                h('div', { class: 'chips' }, mine.map((t) => tag(`${t.tag} ${Math.round(t.score * 100)}%`, t.score >= now ? {} : { class: 'taste-below', title: 'Below the threshold you use now, so not in the tag file' })))));
        }
        return groups;
    }

    async function levelsCard() {
        const d = await api(`/api/thresholds?images=${picked.images}`);
        const row = (name, levels, totals, now) => h('tr', null, h('td', null, name),
            levels.map((level, n) => h('td', { class: 'num' + (Math.abs(level - now) < 0.001 ? ' taste-now' : ''), title: Math.abs(level - now) < 0.001 ? 'The threshold you use now' : null }, totals[n])));
        const done = d.images.filter((i) => i.recorded);
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Tagger thresholds', h('span', { class: 't-plain' }, 'the tags at each level, from one run'))),
            h('p', { class: 't-meta', style: 'margin-bottom:8px' }, `${done.length} of ${d.images.length} images · you use general ${pct(d.now.general)}, character ${pct(d.now.character)} (Label Maker, Settings). Nothing is scored.`),
            d.known_kinds ? null : notice('warn', 'Character tags cannot be told apart.', 'The tagger is not downloaded yet, so its tag list is not on disk. Every tag is listed as general.'),
            d.missing.length ? notice('info', `${plural(d.missing.length, 'image')} ${d.missing.length === 1 ? 'has' : 'have'} no confidence recorded.`, 'In Label Maker (Tags), tag them, or choose "Only record how sure the tagger is" for tag files made elsewhere.') : null,
            d.partial.length ? notice('info', `${plural(d.partial.length, 'image was', 'images were')} tagged before the app kept every confidence.`, `Only the tags that made it into the file are known for ${d.partial.length === 1 ? 'it' : 'them'}, so the lower levels are short. Tag ${d.partial.length === 1 ? 'it' : 'them'} again to see every level.`) : null,
            h('div', { class: 'table-wrap' }, h('table', null,
                h('thead', null, h('tr', null, h('th', null, 'Tags in all'), d.general_levels.map((l) => h('th', { class: 'num' }, pct(l))))),
                h('tbody', null, row('General', d.general_levels, d.general_totals, d.now.general)))),
            h('div', { class: 'table-wrap', style: 'margin-top:8px' }, h('table', null,
                h('thead', null, h('tr', null, h('th', null, 'Tags in all'), d.character_levels.map((l) => h('th', { class: 'num' }, pct(l))))),
                h('tbody', null, row('Character', d.character_levels, d.character_totals, d.now.character)))),
            done.map((image) => h('div', { class: 'taste-grid', style: 'grid-template-columns:120px minmax(0, 1fr)' },
                h('div', null,
                    h('img', { src: thumbUrl(image.id), loading: 'lazy', style: 'cursor:zoom-in', title: 'Click to see the image at full size', onclick: () => viewImage(image.id, image.rel), ...pictureSize(image.id) }),
                    h('div', { class: 'hint', style: 'word-break:break-all' }, image.rel)),
                h('div', null,
                    image.character.length ? [h('h3', null, 'Character'), bands(image.character, d.character_levels, d.now.character)] : null,
                    h('h3', null, 'General'), image.general.length ? bands(image.general, d.general_levels, d.now.general) : h('p', { class: 't-help' }, `No general tag at ${pct(d.general_levels[0])} or above.`)))));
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
        if (leftSlot && leftSlot.isConnected) keepFocus(leftSlot, () => leftSlot.replaceChildren(runCard(), imagesCard()));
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
            checkArms();
            await render();
        }),
        reset: () => { openTrial = null; shownHints = null; resultsSlot = null; },
        // From Recipe Box (Prompts): tick this recipe as an arm, keeping the ones already ticked to compare with.
        // From Label Maker (Tags): try the dataset's own tags here before the model places them for real.
        tryOwnTags: (which) => { ownPicked.which = which === 'style' ? 'style' : 'own'; ownPicked.arms = new Set(); ownPicked.list = null; what = 'owntags'; localStorage.setItem('tasteWhat', what); showTab('bench'); },
        // From Recipe Box (Prompts): use this critic prompt in Bad Apples (the caption check).
        useCritic: (id) => { applePicked.recipe = id; what = 'apples'; localStorage.setItem('tasteWhat', what); showTab('bench'); },
        useRecipe: (id) => { picked.arms.add(id); what = 'caption'; localStorage.setItem('tasteWhat', what); showTab('bench'); },
    };
})();
