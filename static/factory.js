// Candy Factory (Run), build piece 5: the whole folder, step after step. The steps are design doc 4's: hints, tags,
// the tag check, your review, the captions, the code checks, then saving the files (piece 4). The tag steps live in
// Label Maker (Tags); this tab shows where each stands, starts the tag check, and stops for your review. The captions
// are written only when you click, and kept in the app.

(function () {
    const panel = $('#panel-run');
    let page = null;                              // what /api/factory returned
    let scope = 'new';                            // which images the run takes
    let freshSheets = false;                      // with "Every image": make the fact sheets again too
    let checkScope = 'new';                       // which captions the caption check takes
    let showing = ['all', 'apples', 'flagged', 'look', 'stale'].includes(localStorage.getItem('factoryShow')) ? localStorage.getItem('factoryShow') : 'all';
    const live = new Map();                       // image id -> the caption in flight
    const thinkingOpen = new Map();
    let stepsSlot = null, liveSlot = null, listSlot = null, filterSlot = null;
    const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

    async function load() {
        page = await api('/api/factory');
        syncFlights(page.job.in_flight);
        watch();
    }

    // Whenever a job here runs, its progress is also asked for when live updates go quiet.
    function watch() {
        if (!page) return;
        if (['running', 'paused'].includes(page.job.state)) {
            watchJob('factory', '/api/factory/status', (status) => [{ type: 'factory_progress', ...status.job, state: status.job.state === 'paused' ? 'running' : status.job.state, real: status.job.state }]);
        }
        if ((page.check_job || {}).state === 'running') watchJob('check', '/api/factory/status', (status) => [{ type: 'check_progress', ...status.check_job }]);
        if (page.tag_job.state === 'running') watchJob('tags', '/api/tags/status', (status) => [{ type: 'tags_progress', ...status.job }]);
    }

    function syncFlights(list) {
        const now = new Set((list || []).map((card) => card.id));
        for (const id of [...live.keys()]) if (!now.has(id)) { live.delete(id); thinkingOpen.delete(id); }
        for (const card of list || []) live.set(card.id, { ...(live.get(card.id) || {}), ...card });
    }

    const busy = () => ['running', 'paused'].includes(page.job.state);
    const checking = () => (page.check_job || {}).state === 'running';
    const otherBusy = () => page.tag_job.state === 'running' || (page.tagger_job || {}).state === 'running' || checking();

    // ---- The left column: the steps -----------------------------------------------------------

    function step(number, title, plain, body, actions = []) {
        return h('div', { class: 'factory-step' },
            h('div', { class: 'factory-num', 'aria-hidden': 'true' }, number),
            h('div', null,
                h('h3', null, title, plain ? h('span', { class: 't-plain' }, plain) : null),
                body,
                actions.filter(Boolean).length ? h('div', { class: 'row factory-actions' }, actions) : null));
    }

    function stepsCard() {
        const s = page.steps;
        const tagJob = page.tag_job;
        const checking = tagJob.state === 'running';
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'The steps', h('span', { class: 't-plain' }, 'one step over every image before the next'))),
            step(1, 'Hints', 'in Pantry (Images)', h('p', { class: 't-help' }, `${s.hints} of ${s.images} images have a hint. A hint is the biggest single help the model gets. `,
                App.dataset.settings.known_facts ? 'This dataset has a dataset hint (in step 5).' : 'This dataset has no dataset hint yet (in step 5).'),
                [h('button', { class: 'quiet small', onclick: () => showTab('dataset') }, 'Write hints')]),
            step(2, 'Tags', 'the tagger, in Label Maker (Tags)', h('p', { class: 't-help' }, `${s.tagged} of ${s.images} images have a tag file.`),
                [h('button', { class: 'quiet small', onclick: () => showTab('labels') }, 'Open Label Maker')]),
            step(3, 'Tag check', 'the model looks at each list',
                checking ? h('div', { class: 'progress' },
                    h('div', { class: 'progress-top' }, h('span', null, `${tagJob.done} of ${tagJob.total} ${tagJob.kind === 'notes' ? 'tag notes applied' : 'images checked'}`), h('span', { class: 't-meta' }, `up to ${tagJob.at_once} at once`)),
                    h('div', { class: 'progress-bar' }, h('i', { style: `width:${tagJob.total ? (tagJob.done / tagJob.total) * 100 : 0}%` })))
                    : h('p', { class: 't-help' }, `${s.checked} checked and up to date; ${s.to_check} not checked yet or out of date.`, tagJob.message ? ` ${tagJob.message}` : ''),
                [checking ? null : h('button', { class: s.to_check ? '' : 'quiet', disabled: !s.to_check || busy() || otherBusy(), onclick: (e) => act(e.target, async () => {
                    const data = await api('/api/tags/check', 'POST', { scope: 'new' });
                    page.tag_job = data.job;
                    watch();
                    render();
                }) }, `Check the tags (${s.to_check})`)]),
            step(4, 'Your review', 'in Label Maker (Tags)', h('div', null,
                h('p', { class: 't-help' }, 'The run stops here. Look over every list, write tag notes where the model went wrong, and send them. Then come back and write the captions.'),
                h('div', { class: 'chips', style: 'margin-top:8px' },
                    s.notes_waiting ? chip('warn', `${plural(s.notes_waiting, 'image')} with tag notes not sent`) : chip('ok', 'no tag notes waiting'),
                    s.need_look ? chip('warn', `${s.need_look} need a look`) : null,
                    s.not_saved ? tag(`${s.not_saved} not saved to the tag files`, { title: 'The captions read each reviewed list from the app, so saving to the tag files can wait.' }) : null)),
                [h('button', { class: 'quiet small', onclick: () => showTab('labels') }, 'Review the tags')]),
            captionStep(),
            step(6, 'Code checks', 'flags only', h('p', { class: 't-help' },
                s.written ? `${s.flagged} of ${s.written} captions have a flagged sentence: banned words (this dataset's Leave-Out Jars), hedges, a body part's own left or right, or a slip in form (a raw tag with an underscore, a rating code, a line break, a double space). No caption is changed.`
                    : 'They flag each caption as it is written.'),
                [s.flagged ? h('button', { class: 'quiet small', onclick: () => setShowing('flagged') }, 'Show the flagged ones') : null]),
            checkStep(),
            saveStep());
    }

    // Step 7: Bad Apples, the caption check. It reads the captions as they stand and flags the ones worth reading first.
    function checkStep() {
        const s = page.steps, job = page.check_job || {}, c = page.critic, running = checking();
        const asks = c.method !== 'code';
        const have = s.apples_checked + s.apples_to_check;
        const count = checkScope === 'all' ? have : s.apples_to_check;
        const saveCritic = (change) => act(null, async () => { await api('/api/settings', 'PUT', change); Object.assign(App.settings, change); await load(); refreshSteps(); });
        const start = h('button', { disabled: running || busy() || otherBusy() || !count || (asks && !c.model && !page.model), onclick: (e) => act(e.target, async () => {
            page = await api('/api/factory/check', 'POST', { scope: checkScope });
            watch();
            render();
        }) }, `Check the captions (${count})`);
        const stop = h('button', { class: 'quiet', disabled: job.stopping, onclick: (e) => act(e.target, async () => { page.check_job = (await api('/api/factory/check/stop', 'POST')).check_job; refreshSteps(); }) }, job.stopping ? 'Stopping…' : 'Stop');
        return step(7, 'Bad Apples', 'the caption check', h('div', null,
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, have ? `${s.apples_checked} of ${have} captions checked: ${s.apples_flagged} flagged, ${s.apples_glance} worth a glance${s.apples_failed ? `, ${s.apples_failed} need a look` : ''}.` : 'No captions to check yet.',
                ' It finds the captions with a factual mistake so you read those first. It only flags: no caption is changed. What it finds is shown here and in the Sorting Table (Review), and Sweet Talk is told about it.'),
            running ? h('div', { class: 'progress', role: 'status' },
                h('div', { class: 'progress-top' }, h('span', null, `${job.done} of ${job.total} captions checked`, job.flagged ? `, ${job.flagged} flagged` : '', job.failed ? `, ${job.failed} need a look` : ''),
                    h('span', { class: 't-meta' }, job.stopping ? 'Stopping: the checks in flight finish.' : (job.now || []).slice(0, 3).join(', '))),
                h('div', { class: 'progress-bar' }, h('i', { style: `width:${job.total ? (job.done / job.total) * 100 : 0}%` })))
                : job.message ? notice(job.state === 'failed' ? 'error' : job.state === 'stopped' ? 'info' : 'ok', job.message) : null,
            h('details', { keep: 'factory-check-settings' }, h('summary', null, 'How it checks'),
                field('Method', h('select', { disabled: running, onchange: (e) => saveCritic({ critic_method: e.target.value }) },
                    [...c.methods].reverse().map((m) => h('option', { value: m.id, selected: m.id === c.method }, m.name))),
                    { help: (c.methods.find((m) => m.id === c.method) || {}).about + '. A + B is the one that did best in your tests.' }),
                asks ? choice('checkbox', 'Thinking on for the critic', { checked: c.thinking, disabled: running, help: 'Slower. Turn it off if the critic model has no thinking, or runs out of room before its answer.',
                    onchange: (e) => saveCritic({ critic_thinking: e.target.checked }) }) : null,
                h('p', { class: 't-meta' }, asks ? `Critic model: ${c.model || `${page.model || 'none chosen'} (the caption model)`} · temperature 0.2 · prompt "Caption critic" from Recipe Box (Prompts). To compare methods or prompts, use Taste Test, "Caption check".` : 'No model is asked.')),
            asks && !c.model ? notice('warn', 'The critic is the model that wrote the captions.', 'It tends to agree with its own misreadings. Pick a model from another family under "Caption critic" in Candy Shop (Connect).') : null,
            field('Which captions', segmented([['new', `Not checked, or changed since (${s.apples_to_check})`], ['all', `Every caption (${have})`]], checkScope,
                (value) => { checkScope = value; refreshSteps(); }, { label: 'Which captions', disabled: running }))),
            [running ? stop : start, s.apples_flagged ? h('button', { class: 'quiet small', onclick: () => setShowing('apples') }, 'Show the flagged ones') : null]);
    }

    // Step 8 (piece 4): the captions into picture_nl.txt and the reviewed tags into picture.txt, after asking.
    function saveStep() {
        const plan = page.save, skipped = plan.skipped;
        const count = plan.new + plan.replace;
        const left = Object.entries(skipped).filter(([, names]) => names.length);
        return step(8, 'Save to the files', 'what your trainer reads', h('div', null,
            h('p', { class: 't-help' }, 'Each caption goes into its picture_nl.txt, and each reviewed tag list into its picture.txt. The old files are kept in each image\'s history.'),
            h('div', { class: 'chips', style: 'margin-top:8px' },
                tag(`${plan.new} new caption files`), plan.replace ? chip('warn', `${plan.replace} replace a caption file`, { title: 'These images already have a picture_nl.txt with other text. The old text is kept in the image\'s history.' }) : null,
                plan.same ? tag(`${plan.same} already saved`) : null, tag(`${plan.tags} tag lists to save`)),
            left.length ? h('p', { class: 't-help', style: 'margin-top:8px' }, 'Left alone: ', left.map(([why, names]) => `${names.length} ${why} (${names.slice(0, 3).join(', ')}${names.length > 3 ? '…' : ''})`).join('; '), '.') : null),
            [h('button', { disabled: busy() || !(count || plan.tags), onclick: (e) => act(e.target, async () => {
                const parts = [count ? `${plural(count, 'caption file')}` : null, plan.tags ? `${plural(plan.tags, 'tag file')}` : null].filter(Boolean);
                if (!confirm(`Write ${parts.join(' and ')} into your dataset folder?${plan.replace ? `\n\n${plural(plan.replace, 'caption file')} already ${plan.replace === 1 ? 'holds' : 'hold'} other text; it is kept in the image's history.` : ''}${page.lists_locked ? '\n\nYour tag files are locked against automatic changes; this is your own step, so the reviewed lists are written anyway.' : ''}`)) return;
                const data = await api('/api/factory/save', 'POST', {});
                const r = data.result;
                page = data;
                toast(`Saved ${plural(r.captions, 'caption file')} and ${plural(r.tags.saved, 'tag file')}.${r.unchanged ? ` ${r.unchanged} already matched.` : ''}`);
                render();
            }) }, `Save to the files (${count + plan.tags})`),
            h('a', { href: '/api/factory/export', title: 'Every image, step by step: tags, tag check, notes, the reviewed list, the caption and its checks' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
            h('a', { href: '/api/factory/export?format=json', title: 'The same, with every request, for a script or a model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)'))]);
    }

    // The trigger word, shared with Label Maker (Tags), and whether the captions carry it as the character's name.
    function nameField(running) {
        const n = page.name;
        const input = h('input', { type: 'text', value: n.trigger, placeholder: 'such as KountKandy', spellcheck: 'false', disabled: running, 'aria-label': 'Trigger word',
            onchange: (e) => act(null, async () => {
                const word = e.target.value.trim();
                if (word === n.trigger) return;
                const ask = n.trigger ? `Change "${n.trigger}" to "${word || '(no trigger word)'}" in the tag files too?` : word ? `Put "${word}" in front of every tag file too?` : null;
                const files = !!ask && n.tagged > 0 && confirm(`${ask}\n\nOK: the tag files and the tag reviews change; the old files stay in each image's history.\nCancel: only the word for new tag files changes.`);
                const result = await api('/api/tags/trigger', 'PUT', { trigger: word, files });
                if (App.dataset.open) App.dataset.settings.trigger = result.lists.trigger;
                toast(result.locked ? 'The tag files are locked, so they were not changed.' : word ? `The trigger word is now "${word}".` : 'This dataset has no trigger word now.', !!result.locked);
                await reload();
            }) });
        return h('div', null,
            field('Trigger word', input, { plain: 'the same one as in Label Maker (Tags)', help: 'It leads every tag file. Change it here or there; both boxes show the same word.' }),
            choice('checkbox', 'Write it in the captions too, as the character\'s name', { checked: n.on, disabled: running || !n.trigger,
                help: n.trigger ? `The caption step is told her name is "${n.trigger}" and to spell it exactly. For a character LoRA: your trainer mixes tags and captions, so the word should be in both. A caption that comes back without it is flagged in step 6. Captions written before you change this show as out of date.`
                    : 'Set a trigger word first.',
                onchange: (e) => act(null, async () => { await api('/api/dataset/settings', 'PUT', { caption_name: e.target.checked }); await reload(); }) }));
    }

    function captionStep() {
        const s = page.steps, job = page.job, running = busy();
        const recipe = page.recipes.find((r) => r.id === page.recipe) || {};
        const kindSeg = segmented(Object.entries(page.kinds), page.kind, (value) => saveSettings({ kind: value, recipe: '' }), { label: 'Kind of dataset', disabled: running });
        const recipeSelect = h('select', { disabled: running, onchange: (e) => saveSettings({ recipe: e.target.value }) },
            page.recipes.map((r) => h('option', { value: r.id, selected: r.id === page.recipe },
                `${r.name}${r.default ? ' · default' : ''}${r.two_step ? ' · two-step' : ''}${r.not_ready ? ' · not ready' : ''}${r.thinking ? '' : ' · thinking off'}`)));
        const write = h('button', { disabled: running || otherBusy() || !!page.recipe_not_ready || !page.model, onclick: (e) => act(e.target, async () => {
            const warn = [];
            if (s.notes_waiting) warn.push(`${plural(s.notes_waiting, 'image has', 'images have')} tag notes not sent yet`);
            if (s.to_check && s.checked) warn.push(`${plural(s.to_check, 'image\'s tags are', 'images\' tags are')} not checked or out of date`);
            if (scope === 'all' && s.written) warn.push(`${plural(s.written, 'caption')} already written will be written again (the old ones are replaced in the app)`);
            if (warn.length && !confirm(`${warn.join('; ')}.\n\nWrite the captions anyway? Each one uses the image's tags as they are now.`)) return;
            live.clear();
            page = await api('/api/factory/start', 'POST', { scope, fresh_sheets: scope === 'all' && freshSheets });
            syncFlights(page.job.in_flight);
            watch();
            render();
        }) }, `Write the captions (${scope === 'all' ? s.images : scope === 'failed' ? s.no_answer : s.to_write})`);
        const controls = running ? [
            job.state === 'paused' ? h('button', { onclick: (e) => act(e.target, () => control('resume')) }, 'Resume')
                : h('button', { class: 'quiet', disabled: job.pausing || job.stopping, onclick: (e) => act(e.target, () => control('pause')) }, job.pausing ? 'Pausing…' : 'Pause'),
            h('button', { class: 'quiet', disabled: job.stopping, onclick: (e) => act(e.target, async () => {
                if (!confirm('Cancel the run? The captions in flight finish, and every caption written so far is kept.')) return;
                await control('stop');
            }) }, job.stopping ? 'Cancelling…' : 'Cancel')] : [write];
        return step(5, 'Captions', recipe.two_step ? 'two requests per image' : 'one request per image', h('div', null,
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, `${s.written} of ${s.images} written`, s.failed ? `, ${s.failed} failed` : '', s.stale ? `, ${s.stale} out of date` : '', '.',
                recipe.two_step ? ' Each caption is written from the image\'s fact sheet, its reviewed tags (or its tag file, where the tags were not checked), its own hint and the dataset hint. The trigger word is sent only when you tick "Write it in the captions too" below.' : ' Each caption gets the image, its reviewed tags (or its tag file, where the tags were not checked), its own hint and the dataset hint. The trigger word is sent only when you tick "Write it in the captions too" below.'),
            datasetHintBox({ disabled: running, onsave: () => reload() }),
            field('Kind of dataset', kindSeg),
            nameField(running),
            field('Recipe', recipeSelect, { plain: 'from Recipe Box (Prompts)', help: ['The default is the one Recipe Box marks for this kind. ',
                h('a', { href: '#', onclick: (e) => { e.preventDefault(); App.tabs.recipes.open(page.recipe); } }, 'Open it in Recipe Box'), '.'] }),
            page.recipe_not_ready ? notice('warn', 'This recipe is not ready.', page.recipe_not_ready) : null,
            !page.model ? notice('warn', 'No model is chosen.', 'Pick one in Candy Shop (Connect).') : null,
            recipe.two_step ? h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'This recipe works in two steps, each over every image before the next starts. Step 1: the model looks at each image with your hints, and no tags, and fills in a fact sheet. Step 2: it gets the image again with the fact sheet, the tags and your hints, and writes each caption (a recipe can switch the image off in step 2, in Recipe Box). A fact sheet is kept and reused until the image, its hint, the dataset hint or the fact sheet prompt changes.') : null,
            field('Which images', segmented([['new', `Not written, failed or out of date (${s.to_write})`], ['failed', `Failed only (${s.no_answer})`], ['all', `Every image (${s.images})`]], scope,
                (value) => { scope = value; refreshSteps(); }, { label: 'Which images', disabled: running }),
                { help: '"Failed only" takes just the images whose last try gave no caption, most often because the model used all its thinking room. Out-of-date captions are left as they are.' }),
            recipe.two_step && scope === 'all' ? choice('checkbox', 'Make the fact sheets again too', { checked: freshSheets, disabled: running,
                help: 'Unticked: a fact sheet that is still good is reused, and only the captions are written again.',
                onchange: (e) => { freshSheets = e.target.checked; } }) : null),
            controls);
    }

    async function control(action) {
        const data = await api(`/api/factory/${action}`, 'POST');
        page.job = data.job;
        refreshSteps();
        refreshLive();
    }

    async function saveSettings(change) {
        await act(null, async () => {
            page = await api('/api/factory/settings', 'PUT', change);
            if (App.dataset.open && change.kind) App.dataset.settings.prefill_id = change.kind;
            refreshSteps();
        });
    }

    // ---- The right column: what is being written, then the captions --------------------------------------

    function flightBox(card) {
        const think = card.thinking ? h('details', { class: 'taste-think', open: thinkingOpen.has(card.id) ? thinkingOpen.get(card.id) : !card.text,
            ontoggle: (e) => thinkingOpen.set(card.id, e.target.open) },
            h('summary', null, 'Thinking', h('span', { class: 'plain' }, 'not part of the caption')), h('pre', null, (card.thinking || '').slice(-1500))) : null;
        return h('div', { class: 'taste-flight well' },
            h('div', { class: 'hint', title: card.rel }, h('b', null, card.rel)),
            h('div', { class: 't-meta' }, `${card.seconds || 0} s`),
            think,
            h('p', { class: 'taste-text' }, card.text || (card.thinking ? '' : 'Waiting for the first words…')));
    }

    function liveView() {
        const job = page.job;
        if (!busy()) return job.message ? notice(job.state === 'failed' ? 'error' : job.state === 'stopped' ? 'info' : 'ok', job.message) : null;
        const cards = [...live.values()].sort((a, b) => a.order - b.order);
        const what = job.state === 'paused' ? 'Paused. Click Resume to go on.' : job.stopping ? 'Cancelling: the captions in flight finish, no new one starts.'
            : job.pausing ? 'Pausing: the captions in flight finish first.' : cards.length ? `${cards.length} being written now, up to ${job.at_once} at once` : 'Getting ready…';
        const sheets = job.steps === 2 && job.step_number === 1;
        return h('div', { class: 'card', role: 'status' },
            h('div', { class: 'card-head' }, h('h2', null, 'Now writing', h('span', { class: 't-plain' }, job.recipe || ''))),
            h('div', { class: 'progress' },
                h('div', { class: 'progress-top' }, h('span', null, job.steps === 2 ? `Step ${job.step_number} of 2: ${job.step || 'getting ready'} · ` : '',
                    sheets ? `${job.step_done} of ${job.step_total} fact sheets` : `${job.done} of ${job.total} captions written`, job.failed ? `, ${job.failed} failed` : ''), h('span', { class: 't-meta' }, what)),
                rockCandy(sheets ? (job.step_total ? job.step_done / job.step_total : 1) : (job.total ? job.done / job.total : 0))),
            cards.length ? h('div', { class: 'taste-flights', style: 'margin-top:12px' }, cards.map(flightBox)) : null,
            pollingNote());
    }

    const needsLook = (r) => !!r.error;
    // The caption check's verdict on the caption as it stands now, or '' when it has none that is current.
    const appleNow = (r) => (r.critique && !r.critique.stale && !r.critique.error ? r.critique.verdict : '');
    function shown(r) {
        if (showing === 'apples') return appleNow(r) === 'flagged';
        if (showing === 'flagged') return r.flags.length > 0;
        if (showing === 'look') return needsLook(r);
        if (showing === 'stale') return !!r.stale;
        return true;
    }

    function setShowing(value) {
        showing = value;
        localStorage.setItem('factoryShow', value);
        if (filterSlot) filterSlot.replaceChildren(filterBar());
        drawList();
    }

    function filterBar() {
        const rows = page.images;
        return segmented([['all', `All (${rows.length})`], ['apples', `Bad apples (${rows.filter((r) => appleNow(r) === 'flagged').length})`], ['flagged', `Code flags (${rows.filter((r) => r.flags.length).length})`],
            ['look', `Failed or cut off (${rows.filter(needsLook).length})`], ['stale', `Out of date (${rows.filter((r) => r.stale).length})`]],
        showing, setShowing, { label: 'Which captions to show' });
    }

    function statusChips(r) {
        const apple = appleNow(r) === 'flagged' ? chip('bad', 'bad apple', { title: 'The caption check (Bad Apples) put a high flag on this caption.' }) : null;
        if (!r.done) return [tag(r.file === 'none' ? 'not written yet' : 'caption file only', { title: r.file === 'none' ? '' : 'Its picture_nl.txt holds a caption that this app did not write.' }), apple];
        const out = [];
        if (r.error && !r.caption) out.push(chip('bad', 'failed'));
        else if (r.error) out.push(chip('warn', 'cut off', { title: r.error }));
        else out.push(chip('ok', 'written'));
        if (r.stale) out.push(chip('warn', 'out of date', { title: `Since it was written, ${r.stale}. Write it again with "Not written, failed or out of date".` }));
        if (r.flags.length) out.push(chip('warn', `${plural(r.flags.length, 'sentence')} flagged`));
        if (apple) out.push(apple);
        if (r.caption) out.push(tag(`${r.words} words`));
        if (r.caption && !r.error) out.push(r.file === 'same' ? tag('in the file', { title: r.saved_at ? `Saved ${new Date(r.saved_at * 1000).toLocaleString()}` : 'Its picture_nl.txt already holds this caption.' })
            : r.file === 'other' ? chip('info', 'file holds other text', { title: 'Its picture_nl.txt holds different text. Saving replaces it, and keeps the old text in history.' })
                : chip('info', 'not saved yet'));
        return out;
    }

    function captionRow(r) {
        return h('div', { class: 'factory-row', 'data-id': r.id },
            h('img', { src: thumbUrl(r.id), loading: 'lazy', alt: r.rel, title: 'Click to see the image at full size', onclick: () => viewImage(r.id, r.rel) }),
            h('div', { style: 'min-width:0' },
                h('div', { class: 'spread' }, h('b', { class: 'factory-name' }, r.rel), h('span', { class: 'chips' }, statusChips(r))),
                r.caption ? h('p', { class: 'factory-caption' }, markFlags(r.caption, r.flags, r.critique && !r.critique.stale ? r.critique.flags : null)) : null,
                r.flag_line ? h('p', { class: 't-help' }, chip('warn', 'code checks'), ' ', r.flag_line, '. Flags only: the caption is as the model wrote it.') : null,
                r.error ? notice(r.caption ? 'warn' : 'error', r.error) : null,
                appleBlock(r.critique, { more: r.critique && !r.critique.stale && r.critique.model ? h('button', { class: 'ghost small', onclick: () => showCheck(r) }, 'What the critic saw') : null }),
                r.partial ? h('details', null, h('summary', { class: 't-meta' }, 'What it had written when it was stopped'), h('p', { class: 't-help' }, r.partial)) : null,
                r.sheet ? h('details', { keep: `factory-sheet-${r.id}` }, h('summary', { class: 't-meta' }, 'Fact sheet', h('span', { class: 't-plain' }, 'what the model wrote from the image alone, before the tags')),
                    h('pre', { class: 'payload' }, r.sheet)) : null,
                r.done ? h('div', { class: 'row', style: 'margin-top:4px' },
                    h('span', { class: 't-meta' }, [r.recipe, `tags: ${r.tags_from}`, r.shown ? `hint: ${r.shown.hint ? 'yes' : 'no'}` : null,
                        r.two_step && r.sheet_seconds != null ? `${r.sheet_seconds} s fact sheet + ${r.seconds} s caption` : `${r.seconds} s`,
                        `thinking ${r.thinking ? 'on' : 'off'}${r.thinking === r.thought ? '' : r.thought ? ', but it thought' : ', none seen'}`].filter(Boolean).join(' · ')),
                    h('button', { class: 'ghost small', onclick: () => showRequest(r) }, 'Request')) : null));
    }

    function showRequest(r) {
        act(null, async () => {
            const d = await api(`/api/factory/${r.id}/request`);
            const system = (((d.request || {}).messages || []).find((m) => m.role === 'system') || {}).content || '(none)';
            overlay(h('div', { class: 'modal' },
                h('h2', null, 'Exact request: ', r.rel),
                h('p', { class: 'hint', style: 'margin:6px 0 12px' }, d.sheet ? `Recipe "${(d.recipe || {}).name}", ${d.model}. Two requests: step 1 with the image and no tags, then step 2 with the fact sheet, the tags and your hints, and the image again unless the recipe switches that off. Nothing from any other image is in either.`
                    : `Recipe "${(d.recipe || {}).name}", ${d.model}. One image and the text below; nothing from any other image is in it.`),
                d.sheet ? [h('h3', null, 'Step 1: the message sent with the image'), h('pre', { class: 'payload' }, d.sheet.message || ''),
                    d.sheet.current ? null : notice('info', 'The fact sheet has been made again since this caption was written.', 'What is shown here is the newer one.'),
                    h('h3', { style: 'margin-top:12px' }, 'The fact sheet it wrote'), h('pre', { class: 'payload' }, d.sheet.text || `(failed: ${d.sheet.error})`),
                    d.sheet.thinking ? h('details', null, h('summary', { class: 't-meta' }, 'The model\'s thinking in step 1'), h('pre', { class: 'payload' }, d.sheet.thinking)) : null,
                    h('details', null, h('summary', { class: 't-meta' }, 'Step 1\'s whole request, as sent'), h('pre', { class: 'payload' }, JSON.stringify(d.sheet.request || {}, null, 2))),
                    h('h3', { style: 'margin-top:12px' }, (d.recipe || {}).step2_image === false ? 'Step 2: the message, with no image' : 'Step 2: the message sent after the image')] : h('h3', null, 'The message sent with the image'),
                h('pre', { class: 'payload' }, d.message || ''),
                d.thinking ? [h('h3', { style: 'margin-top:12px' }, 'The model\'s thinking'), h('pre', { class: 'payload' }, d.thinking)] : null,
                h('h3', { style: 'margin-top:12px' }, 'System prompt'), h('pre', { class: 'payload' }, system),
                h('h3', { style: 'margin-top:12px' }, 'The whole request, as sent'), h('pre', { class: 'payload' }, JSON.stringify(d.request || {}, null, 2))), { center: true });
        });
    }

    function showCheck(r) {
        act(null, async () => {
            const d = await api(`/api/factory/${r.id}/check`);
            overlay(h('div', { class: 'modal' },
                h('h2', null, 'Caption check: ', r.rel),
                h('p', { class: 'hint', style: 'margin:6px 0 12px' }, `${d.model}, prompt "${d.prompt || 'Caption critic'}", ${d.seconds} s. It was sent this one image and the text below; nothing from any other image is in it.`),
                h('h3', null, 'The message sent after the image'), h('pre', { class: 'payload' }, d.message || ''),
                h('h3', { style: 'margin-top:12px' }, 'The critic\'s reply'), h('pre', { class: 'payload' }, d.reply || '(no reply)'),
                d.reasoning ? [h('h3', { style: 'margin-top:12px' }, 'The critic\'s thinking'), h('pre', { class: 'payload' }, d.reasoning)] : null), { center: true });
        });
    }

    function drawList() {
        if (!listSlot) return;
        const rows = page.images.filter(shown);
        listSlot.replaceChildren(rows.length ? rows.map(captionRow) : h('p', { class: 't-help' }, showing === 'all' ? 'No images.' : 'None here.'));
    }

    function captionsCard() {
        listSlot = h('div', { class: 'factory-list' });
        filterSlot = h('div', null, filterBar());
        drawList();
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Captions', h('span', { class: 't-plain' }, 'kept in the app until you save them')), filterSlot),
            listSlot);
    }

    // ---- The tab ---------------------------------------------------------------------------------

    function refreshSteps() { if (stepsSlot && stepsSlot.isConnected) stepsSlot.replaceChildren(stepsCard()); }
    function refreshLive() { if (liveSlot && liveSlot.isConnected) liveSlot.replaceChildren(liveView()); }

    function render() {
        stepsSlot = h('div', null, stepsCard());
        liveSlot = h('div', null, liveView());
        panel.replaceChildren(h('div', { class: 'cols side-left' }, stepsSlot, h('div', null, liveSlot, captionsCard())));
    }

    // After each caption, the list and the counts are fetched again, a moment later so a fast run is not one fetch per caption.
    const reload = debounce(() => act(null, async () => {
        if (App.tab !== 'run' || !App.dataset.open) return;
        page = await api('/api/factory');
        syncFlights(page.job.in_flight);
        refreshSteps();
        refreshLive();
        if (filterSlot) filterSlot.replaceChildren(filterBar());
        drawList();
    }), 700);

    on('factory_progress', (event) => {
        if (!page) return;
        const state = event.real || event.state;
        const before = page.job;
        page.job = { ...event, state };
        syncFlights(event.in_flight);
        if (App.tab !== 'run') return;
        refreshLive();
        if (before.done !== event.done || before.state !== state || before.pausing !== event.pausing || before.stopping !== event.stopping) {
            refreshSteps();
            reload();
        }
    });
    on('check_progress', (event) => {
        if (!page) return;
        const before = page.check_job || {};
        page.check_job = event;
        if (App.tab !== 'run') return;
        refreshSteps();
        if (before.done !== event.done || before.state !== event.state) reload();
    });
    on('factory_text', (event) => {
        if (!page || !live.has(event.id)) return;
        live.set(event.id, { ...live.get(event.id), ...event });
        if (App.tab === 'run') refreshLive();
    });
    on('tags_progress', (event) => {
        if (!page || App.tab !== 'run') return;
        const was = page.tag_job.state;
        page.tag_job = event;
        refreshSteps();
        if (was === 'running' && event.state !== 'running') reload();
    });

    App.tabs.run = {
        show: () => act(null, async () => {
            if (!App.dataset.open) { needsDataset(panel); return; }
            await load();
            render();
        }),
    };
})();
