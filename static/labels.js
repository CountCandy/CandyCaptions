// Label Maker (Tags): the tagger (step 1), the model's tag check (step 2), and your review with tag notes (step 3).
// On trial beside steps 1 and 2: the hybrid systems (three taggers, a vote, and the model's audit of what they did
// not agree on). The switch at the top picks the system for this dataset; the review is the same for all of them.
// The tagger and "Apply the lists" write tag files. Nothing the model decides does: the reviewed lists stay in
// the app until the export.

(function () {
    const panel = $('#panel-labels');
    let page = null;                                       // what /api/tags returned
    let scope = 'new';                                     // which images the tag check takes
    let tagScope = 'missing';                              // which images the tagger takes
    let showing = ['all', 'look', 'notes'].includes(localStorage.getItem('labelsShow')) ? localStorage.getItem('labelsShow') : 'all';
    const blocks = new Map();                              // image id -> { el, sig }
    const pendingSaves = new Set();                        // tag notes still on their way to the app
    const drafts = new Map();                              // tag notes typed but not saved yet, by image id
    let query = '';                                        // what the search box holds, as tags are compared
    let listSlot = null, footSlot = null, checkSlot = null, taggerSlot = null, filterSlot = null, hybridSlot = null;
    let hybridScope = 'new', hybridAgain = false;          // which images a hybrid run takes, and whether the taggers run again

    const BY = { check: 'by the check', notes: 'by your notes', you: 'by you', collapsed: 'collapsed' };
    const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

    async function load() { page = await api('/api/tags'); watch(); }

    // Whenever a job here is running, its progress is also asked for when live updates go quiet.
    function watch() {
        if (!page) return;
        if ((page.job || {}).state === 'running') watchJob('tags', '/api/tags/status', (status) => [{ type: 'tags_progress', ...status.job }]);
        if ((page.tag_job || {}).state === 'running') watchJob('tagger', '/api/tags/status', (status) => [{ type: 'tag_progress', ...status.tag_job }]);
        if ((page.own || {}).busy) watchJob('own', '/api/tags/status', (status) => [{ type: 'own_progress', ...status.own_job }]);
        if ((page.hybrid.job || {}).state === 'running') watchJob('hybrid', '/api/tags/status', (status) => [{ type: 'hybrid_progress', ...status.hybrid_job }]);
    }

    // An image's tag notes state, counting what you have typed and not saved yet.
    function notesState(row) {
        if (!drafts.has(row.id)) return row.notes_state;
        const text = drafts.get(row.id).trim(), sent = ((row.notes_round || {}).notes || '').trim();
        return !text ? 'empty' : !sent ? 'unsent' : text === sent ? 'sent' : 'changed';
    }

    // Counted here as well as on the server, so the button and the filters follow your typing at once.
    function counts() {
        const rows = page.images;
        return {
            ...page.counts,
            checked: rows.filter((r) => r.checked).length,
            notes_waiting: rows.filter((r) => r.checked && ['unsent', 'changed'].includes(notesState(r))).length,
            with_notes: rows.filter((r) => r.checked && notesState(r) !== 'empty').length,
            need_look: rows.filter(needsLook).length,
            to_save: rows.filter((r) => r.checked && !r.stale && !r.in_file).length,
        };
    }
    const needsLook = (r) => r.checked && (r.failed || r.notes_failed || (r.unplaced || []).length || r.stale || (r.problems || []).length
        || (r.notes_round && !r.notes_failed && r.changed_by_notes && !r.changed_by_notes.added.length && !r.changed_by_notes.removed.length));

    // ---- The left column: the tagger, the tag check, the Leave-Out Jars ------------------------------------

    const SYSTEM_NAMES = { classic: 'Classic', 'hybrid-a': 'Hybrid A (retired)', 'hybrid-b': 'Hybrid B' };
    const anyRunning = () => (page.job || {}).state === 'running' || (page.tag_job || {}).state === 'running' || (page.hybrid.job || {}).state === 'running';

    function systemCard() {
        const about = {
            classic: 'One tagger writes the tag files, then the model checks each list with your hints (steps 1 and 2 below).',
            'hybrid-b': 'Three taggers vote. Weak lone tags are dropped by code, and only tags all three are sure of skip the model. The model audits the rest, picks one where tags cannot all be true, and picks the viewpoint, framing and gaze from fixed menus.',
        }[page.system];
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Tagging system', h('span', { class: 't-plain' }, 'pick one for this dataset'))),
            segmented([['hybrid-b', 'Hybrid B'], ['classic', 'Classic']], page.system, (value) => act(null, async () => {
                await saveDataset({ tag_system: value });
                page.system = value;
                renderLeft();
                drawList(false);
            }), { label: 'Tagging system', disabled: anyRunning() }),
            h('p', { class: 't-help', style: 'margin-top:8px' }, about),
            h('p', { class: 't-meta', style: 'margin-top:4px' }, 'Hybrid B is the one a new dataset starts with. Your review, tag notes and "Save to the tag files" work the same for both. To compare them on the same images, use Taste Test (Test bench), "Tagging systems".'));
    }

    // The hybrid systems: the three taggers, then the model's audit. One button runs both over the batch.
    function hybridCard() {
        const hy = page.hybrid, job = hy.job || {}, running = job.state === 'running', system = page.system, b = system === 'hybrid-b';
        const cfg = hy.config, todo = hy.to_do[system], c = page.counts;
        // Reviewed by this system, but the audit could not be read or lost a vote: what "No answer" runs again.
        const lost = page.images.filter((r) => r.checked && r.system === system && (r.failed || r.votes_lost)).length;
        const setHybrid = (change) => act(null, async () => {
            try { page = await api('/api/tags/hybrid/settings', 'PUT', change); } finally { renderLeft(); drawList(false); updateFoot(); }
        });
        const number = (key, label, help) => field(label, h('input', { type: 'number', min: 0.01, max: 0.99, step: 0.01, value: cfg[key], disabled: running,
            title: `Starting value: ${hy.defaults[key]}`,
            onchange: (e) => act(null, async () => {
                try { page = await api('/api/tags/hybrid/settings', 'PUT', { [key]: Number(e.target.value) }); } finally { renderLeft(); drawList(false); updateFoot(); }
            }) }), help ? { help } : {});
        const p = b ? 'b' : 'a';
        const kinds = [['character', 'Characters'], ['copyright', 'Series'], ['style', 'Artists and styles'], ['meta', 'Medium and meta'], ['rating', 'Rating']];
        const go = running
            ? h('button', { class: 'quiet', disabled: job.stopping, onclick: (e) => act(e.target, async () => { page = await api('/api/tags/stop', 'POST'); refreshHybrid(); }) },
                job.stopping ? 'Stopping after the ones in flight…' : 'Stop')
            : h('button', { disabled: !hy.installed || anyRunning(), onclick: (e) => act(e.target, async () => {
                const again = hybridScope === 'all' ? c.checked : hybridScope === 'failed' ? lost : page.images.filter((r) => r.checked && (r.stale || r.system !== system)).length;
                if (again && !confirm(`Run ${SYSTEM_NAMES[system]} on ${plural(again, 'image')} that already ${again === 1 ? 'has' : 'have'} a tag review? The earlier answers and your hand edits on them are replaced. Your tag notes are kept, ready to send again. No tag file changes until you save.`)) return;
                page = await api('/api/tags/hybrid', 'POST', { system, scope: hybridScope, again: hybridScope === 'all' && hybridAgain });
                watch();
                refreshAll();
            }) }, 'Tag and audit');
        hybridSlot = h('div', null, hybridLive());
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, SYSTEM_NAMES[system], h('span', { class: 't-plain' }, 'three taggers, then the model\'s audit'))),
            h('p', { class: 't-help' }, 'Steps 1 and 2 in one. Each tagger reads every image once and records how sure it is of each tag; ',
                'both versions, and any change to the thresholds, are worked out from that one reading. Then the model gets one request per image.'),
            hy.installed ? null : notice('warn', 'The hybrid taggers need PyTorch, an extra install.',
                'Close the app, run install-taggers.bat in the app folder (a download of a few GB), and start it again. On Linux or a Mac: uv sync --extra taggers'),
            hy.no_card ? notice('warn', 'The taggers ran on the CPU, which is slow.',
                'This PyTorch cannot use your graphics card. Close the app and run install-taggers.bat in the app folder; it swaps in the NVIDIA build.') : null,
            h('div', { class: 'stack', style: 'margin-bottom:16px' }, hy.models.map((m) => h('div', { class: 'row' },
                m.ready ? chip('ok', m.name, { title: 'Downloaded' }) : tag(m.name, { title: 'Downloaded the first time you run it' }),
                h('span', { class: 't-meta' }, m.ready ? m.about : `${m.about}. Not downloaded yet${m.gated ? ': needs a free Hugging Face login' : ''}.`)))),
            hy.models.some((m) => m.gated && !m.ready) && !hy.token ? notice('info', 'ConvNeXtV2 asks for a Hugging Face login.',
                ['Open ', h('a', { href: 'https://huggingface.co/animetimm/convnextv2_huge.dbv4-full', target: '_blank', rel: 'noopener' }, 'its page'),
                    ', log in and click the button to agree. Then make an access token (Settings, Access Tokens, type Read) and paste it into Candy Shop (Connect), Advanced, "Hugging Face token".']) : null,
            datasetHintBox({ disabled: running, onsave: () => refreshSoon() }),
            field('Prompt', h('select', { disabled: running, onchange: (e) => act(null, async () => {
                await saveDataset({ audit_recipe_b: e.target.value });
                page.audit_recipe[system] = e.target.value;
                renderLeft();
            }) }, page.audit_recipes.map((r) => h('option', { value: r.id, selected: r.id === page.audit_recipe[system] }, `${r.name}${r.edited ? ' · edited' : ''}`))),
                { plain: 'the audit prompt, from Recipe Box (Prompts)', help: [`What the model is told for ${SYSTEM_NAMES[system]} on this dataset. Images already audited keep the prompt they were audited with until you run them again. To try another wording, duplicate a prompt in Recipe Box and pick it here. `,
                    h('a', { href: '#', onclick: (e) => { e.preventDefault(); App.tabs.recipes.open(page.audit_recipe[system]); } }, 'Open this prompt in Recipe Box'), '.'] }),
            h('div', { class: 'stack', style: 'margin-bottom:8px' },
                toggle('Think during the audit', { checked: page.thinking.check, disabled: running, onchange: (e) => saveThinking({ check: e.target.checked }) }),
                toggle('Think when applying tag notes', { checked: page.thinking.notes, disabled: running, onchange: (e) => saveThinking({ notes: e.target.checked }) })),
            field('Which images', segmented([['new', `New or out of date (${todo})`], ['failed', `No answer (${lost})`], ['all', `Every image (${c.images})`]], hybridScope, (value) => { hybridScope = value; renderLeft(); }, { label: 'Which images', disabled: running }),
                { help: '"No answer" takes only the images where the audit could not be read or lost a vote, most often because the model used all its thinking room. The taggers are not run again for them.' }),
            hybridScope === 'all' ? choice('checkbox', 'Run the three taggers again too', { checked: hybridAgain, disabled: running,
                help: `${hy.scored} of ${c.images} images already have all three readings; without this they are reused.`,
                onchange: (e) => { hybridAgain = e.target.checked; } }) : null,
            h('details', { keep: 'labels-thresholds' }, h('summary', null, `Thresholds for ${SYSTEM_NAMES[system]}`),
                h('p', { class: 't-help', style: 'margin:8px 0' }, 'How sure each tagger must be for its vote to count. Hover over a box to see its starting value. A change needs no new reading by the taggers, but lists already made are marked out of date until you run them again.'),
                h('div', { class: 'fields', style: '--cols: 3' },
                    number(`${p}.pixai.general`, 'PixAI, general'), number(`${p}.canary.general`, 'Canary, general'), number(`${p}.convnext.general`, 'ConvNeXtV2, general'),
                    number(`${p}.pixai.character`, 'PixAI, character'), number(`${p}.canary.character`, 'Canary, character'), number(`${p}.convnext.character`, 'ConvNeXtV2, character')),
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'A character name counts for a tagger at or above its character threshold. It is kept without the model when one tagger is at least "Sure of a character", or when two name it and ConvNeXtV2 is one of them. PixAI and Canary alone, or one unsure tagger, send it to the model. A series name comes from PixAI alone: kept at "Sure of a series" or more, sent to the model below that.'),
                h('div', { class: 'fields', style: '--cols: 3' }, number('sure.character', 'Sure of a character'), number('sure.copyright', 'Sure of a series')),
                b ? h('div', { class: 'fields', style: '--cols: 3' }, number('b.consensus', 'All three lean', 'All three at or above this agree, even below their own thresholds.')) : null,
                b ? h('div', { class: 'fields', style: '--cols: 4' },
                    number('b.weak.pixai', 'Weak: PixAI'), number('b.weak.canary', 'Weak: Canary'), number('b.weak.convnext', 'Weak: ConvNeXtV2'), number('b.others', 'Others under')) : null,
                b ? h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'A tag only one tagger voted for is dropped when it scored under "Weak" there and the other two gave it less than "Others under". Hands, held things, the camera and scenes are never dropped this way. Keep each "Weak" value well above that tagger\'s general threshold, or the rule has nothing to drop.') : null,
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Gaze tags such as "looking at viewer" go to the model unless all three taggers vote for them, and always when your hint speaks of where she looks.'),
                h('h3', null, 'What goes to the model', h('span', { class: 't-plain' }, 'added after round 3; untick one to test without it')),
                h('div', { class: 'stack', style: 'margin-bottom:12px' },
                    choice('checkbox', 'Check agreed tags too, unless all three taggers are sure', { checked: cfg.gate, disabled: running,
                        help: 'Kept without the model: only a tag all three taggers vote for, each at "Sure enough to skip the model" or more. Two votes with ConvNeXtV2, and three modest votes, are sent to the model, which keeps them unless the image contradicts them. Unticked: those are kept without the model, as in round 3.',
                        onchange: (e) => setHybrid({ gate: e.target.checked }) }),
                    choice('checkbox', 'Rescue tags your hint states', { checked: cfg.rescue, disabled: running,
                        help: 'A tag your hint states that no tagger was sure of is sent to the model as a candidate: a tag a tagger gave at least 5%, or a phrase of two or more words that is a real tag. Anything after "not", "no" or "without" is left out. Never kept by code.',
                        onchange: (e) => setHybrid({ rescue: e.target.checked }) }),
                    choice('checkbox', 'Pick the gaze from a menu', { checked: cfg.gaze_menu, disabled: running,
                        help: 'The taggers\' gaze tags ("looking at viewer" and the like) become suggestions under a fixed menu, and the model\'s pick replaces them. The audit prompt has to ask for "gaze"; a copy made before this needs that added.',
                        onchange: (e) => setHybrid({ gaze_menu: e.target.checked }) })),
                h('div', { class: 'fields', style: '--cols: 2' }, number('keep_floor', 'Sure enough to skip the model')),
                h('h3', null, 'Parent and child tags', h('span', { class: 't-plain' }, 'after the audit, by code')),
                choice('checkbox', 'Drop a general tag when a more specific one is kept', { checked: cfg.collapse, disabled: running,
                    help: 'A shorter tag goes when a kept longer tag ends in the same word and holds its other words: "apron" under "maid apron", "grey vest" and "sweater vest" under "grey sweater vest". A tag that says what is done with a thing or where it is ("holding wand", "arms behind back") never drops the thing. Each dropped tag is listed with the removed ones, naming the tag that covers it, and one click puts it back.',
                    onchange: (e) => setHybrid({ collapse: e.target.checked }) }),
                field('Pairs with different words', h('textarea', { rows: 8, spellcheck: false, disabled: running || !cfg.collapse, value: cfg.collapse_list,
                    onchange: (e) => setHybrid({ collapse_list: e.target.value }) }),
                    { plain: 'tag that stays -> tag that goes, one per line', help: 'The tag on the left is kept and the one on the right is dropped when an image has both: "hood up -> hood" keeps "hood up" and takes out "hood". For a specific tag that does not end in the general tag\'s word. Several specific tags can share a line, split by " / ". The same words before them still count: "sweater vest -> sweater" also drops "grey sweater" under "grey sweater vest".' }),
                h('h3', null, 'The audit\'s model settings', h('span', { class: 't-plain' }, 'for the hybrid audit only')),
                h('div', { class: 'fields', style: '--cols: 3' },
                    field('Asked', h('div', { class: 'with-unit' }, h('input', { type: 'number', class: 'narrow', min: 1, max: 5, step: 2, value: cfg.audit_votes, disabled: running, title: `Starting value: ${hy.defaults.audit_votes}`,
                        onchange: (e) => setHybrid({ audit_votes: Number(e.target.value) }) }), h('span', null, 'times'))),
                    field('Temperature', h('input', { type: 'number', min: 0, max: 2, step: 0.05, value: cfg.audit_temperature, disabled: running, title: `Starting value: ${hy.defaults.audit_temperature}`,
                        onchange: (e) => act(null, async () => { try { page = await api('/api/tags/hybrid/settings', 'PUT', { audit_temperature: Number(e.target.value) }); } finally { renderLeft(); } }) })),
                    field('Thinking room', h('input', { type: 'number', min: 256, max: 32000, step: 128, value: cfg.audit_thinking, disabled: running, title: `Starting value: ${hy.defaults.audit_thinking}`,
                        onchange: (e) => act(null, async () => { try { page = await api('/api/tags/hybrid/settings', 'PUT', { audit_thinking: Number(e.target.value) }); } finally { renderLeft(); } }) }), { plain: 'tokens' })),
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Asked three times, each tag is removed or picked only when two of the three replies say so, which irons out one-off slips. It takes three times as long; set it to 1 for the old way. The temperature is a little above zero so the three replies can differ. Captions, the Classic tag check and tag notes keep Candy Shop\'s settings. If audits end with "the reply was cut off", raise the thinking room.'),
                h('h3', null, 'Names and metadata', h('span', { class: 't-plain' }, 'untick a kind to leave it out of the lists entirely')),
                h('div', { class: 'choices-row', style: 'margin-bottom:12px' }, kinds.map(([key, label]) => choice('checkbox', label, { checked: cfg.keep_meta.includes(key), disabled: running,
                    onchange: (e) => act(null, async () => {
                        const keep = e.target.checked ? [...cfg.keep_meta, key] : cfg.keep_meta.filter((k) => k !== key);
                        page = await api('/api/tags/hybrid/settings', 'PUT', { keep_meta: keep });
                        renderLeft();
                    }) }))),
                h('div', { class: 'fields', style: '--cols: 4' },
                    number('pixai.copyright', 'Series'), number('pixai.style', 'Artists'), number('pixai.meta', 'Meta'), number('pixai.rating', 'Rating')),
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Artists, medium and rating are kept without a vote and never sent to the model. To keep single tags such as "original" or "character name" out, add them to "Tags never to write" under Leave-Out Jars below.'),
                h('button', { class: 'quiet small', disabled: running, onclick: (e) => act(e.target, async () => { page = await api('/api/tags/hybrid/settings', 'PUT', { reset: true }); renderLeft(); refreshSoon(); }) }, 'Put the starting values back')),
            hybridSlot,
            h('div', { class: 'card-foot' }, go,
                h('span', { class: 'push' },
                    h('a', { href: '/api/tags/export', title: 'Every image\'s tags, how each got where it is, your notes and the final lists' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                    h('a', { href: '/api/tags/export?format=json', title: 'The same, with every request and every tagger\'s scores' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')))));
    }

    function hybridLive() {
        const job = page.hybrid.job || {};
        if (job.state !== 'running') return job.message ? notice(job.state === 'failed' ? 'error' : job.state === 'stopped' ? 'info' : 'ok', job.message) : null;
        return h('div', { class: 'well', role: 'status', style: 'margin-bottom:8px' },
            h('div', { class: 'progress' },
                h('div', { class: 'progress-top' }, h('span', null, `Step ${job.step_number || 1} of ${job.steps}: ${job.step || 'getting ready'}`),
                    h('span', { class: 't-meta' }, job.step_total ? `${job.step_done} of ${job.step_total}` : '')),
                h('div', { class: 'progress-bar' }, h('i', { style: `width:${job.step_total ? (job.step_done / job.step_total) * 100 : 0}%` }))),
            (job.in_flight || []).map((card) => h('div', { class: 'labels-flight' },
                h('div', { class: 't-meta' }, h('b', null, card.rel), ` · ${card.seconds} s`, card.thinking && !card.text ? ' · thinking' : ''),
                card.text ? h('pre', null, card.text.slice(-300)) : card.thinking ? h('pre', { class: 'labels-thinking' }, card.thinking.slice(-300)) : null)),
            pollingNote());
    }

    function refreshHybrid() {
        if (hybridSlot && hybridSlot.isConnected) hybridSlot.replaceChildren(hybridLive());
    }

    function taggerCard() {
        const job = page.tag_job || {}, running = job.state === 'running', c = page.counts;
        const untagged = c.images - c.tagged;
        const lists = page.lists;
        const select = h('select', { disabled: running, onchange: (e) => { tagScope = e.target.value; } },
            [['missing', c.replaced ? `Images with no tag file, or replaced since (${untagged + c.replaced})` : `Images with no tag file (${untagged})`], ['all', `Every image again (${c.images})`], ['scores', 'Only record how sure the tagger is']]
                .map(([value, label]) => h('option', { value, selected: tagScope === value }, label)));
        const bar = (key, fallback) => h('div', { class: 'with-unit' },
            h('input', { type: 'number', class: 'narrow', min: 0.05, max: 0.99, step: 0.05, value: App.settings[key], disabled: running,
                onchange: (e) => act(null, async () => {
                    const value = Math.min(0.99, Math.max(0.05, Number(e.target.value) || fallback));
                    const data = await api('/api/settings', 'PUT', { [key]: value });
                    Object.assign(App, { settings: data.settings, caps: data.caps });
                    e.target.value = value;
                    const summary = e.target.closest('details') && $('summary', e.target.closest('details'));
                    if (summary) summary.textContent = `Settings: tags written at ${Math.round(App.settings.tagger_general * 100)}%, character names at ${Math.round(App.settings.tagger_character * 100)}%`;
                }) }),
            h('span', null, '0 to 1'));
        const go = running
            ? h('button', { class: 'quiet', onclick: (e) => act(e.target, () => api('/api/tagger/stop', 'POST')) }, 'Stop')
            : h('button', { class: untagged ? '' : 'quiet', onclick: (e) => act(e.target, async () => {
                if (tagScope === 'all' && c.tagged && !confirm(`Replace the tag files of all ${c.images} images? The old tags stay in each image's history, and every tag check is marked out of date.`)) return;
                page.tag_job = await api('/api/tagger/run', 'POST', { scope: tagScope, check: false });
                watch();
                renderLeft();
            }) }, 'Tag the images');
        taggerSlot = h('div', { id: 'labelsTagger' }, taggerLine());
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Label Maker', h('span', { class: 't-plain' }, 'the tagger'))),
            h('p', { class: 't-help' }, `Step 1. The tagger reads each image and writes its tags next to it, minus what the Leave-Out Jars and your lists keep out. ${c.tagged} of ${c.images} images have a tag file.`),
            field('Which images', select),
            lists.tags_locked ? notice('info', 'The tag files that are here are locked.', 'Only images with no tag file get one. Untick the lock under Settings to change that.') : null,
            h('details', { keep: 'labels-classic-settings' }, h('summary', null, `Settings: tags written at ${Math.round(App.settings.tagger_general * 100)}%, character names at ${Math.round(App.settings.tagger_character * 100)}%`),
                h('div', { class: 'fields' },
                    field('General tags', bar('tagger_general', 0.35), { help: 'How sure the tagger must be.' }),
                    field('Character tags', bar('tagger_character', 0.80), { help: 'Higher: a wrong name does more harm.' })),
                choice('checkbox', 'Lock the tag files that are already here', {
                    checked: !!lists.tags_locked, disabled: running,
                    help: 'Nothing automatic changes a tag file that exists: not the tagger, not the lists.',
                    onchange: (e) => saveDataset({ tags_locked: e.target.checked }).then(renderLeft) })),
            page.tagger.ready ? null : notice('info', 'The tagger is downloaded the first time you tag.',
                page.tagger.local ? `The folder ${page.tagger.folder} needs model.onnx and selected_tags.csv.` : `It comes from ${page.tagger.source}, about 1.3 GB, and needs the internet once.`),
            taggerSlot,
            h('div', { class: 'card-foot' }, go));
    }

    function taggerLine() {
        const job = page.tag_job || {};
        if (job.state === 'running') {
            return h('div', { class: 'progress', style: 'margin-top:8px' },
                h('div', { class: 'progress-top' }, h('span', null, job.step || 'Getting ready'), h('span', { class: 't-meta' }, job.step_total ? `${job.step_done} of ${job.step_total}` : '')),
                h('div', { class: 'progress-bar' }, h('i', { style: `width:${job.step_total ? (job.step_done / job.step_total) * 100 : 0}%` })));
        }
        if (!job.message) return null;
        return h('div', null, notice(job.state === 'failed' ? 'error' : 'ok', job.message), job.note ? notice('info', job.note) : null);
    }

    function checkCard() {
        const job = page.job || {}, running = job.state === 'running', c = counts();
        const go = running
            ? h('button', { class: 'quiet', disabled: job.stopping, onclick: (e) => act(e.target, async () => { page = await api('/api/tags/stop', 'POST'); refreshLive(); }) },
                job.stopping ? 'Stopping after the ones in flight…' : 'Stop')
            : h('button', { disabled: !c.tagged, onclick: (e) => act(e.target, async () => {
                const again = scope === 'all' ? c.checked : scope === 'failed' ? page.images.filter((r) => r.checked && r.failed).length : page.images.filter((r) => r.checked && r.stale).length;
                if (again && !confirm(`Check the tags of ${plural(again, 'image')} again? The model's earlier answers and your hand edits on them are replaced. Your tag notes are kept, ready to send again.`)) return;
                page = await api('/api/tags/check', 'POST', { scope });
                watch();
                refreshAll();
            }) }, 'Check the tags');
        checkSlot = h('div', { id: 'labelsLive' }, liveView());
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Tag check', h('span', { class: 't-plain' }, 'the model looks at each list'))),
            h('p', { class: 't-help' }, 'Step 2. One request per image, with its tags, its own hint and the dataset hint. The trigger word is never sent, so the model cannot remove it.'),
            datasetHintBox({ disabled: running, onsave: () => refreshSoon() }),
            field('Prompt', h('select', { disabled: running, onchange: (e) => act(null, async () => {
                await saveDataset({ tag_recipe: e.target.value });
                page.recipe = e.target.value;
            }) }, page.recipes.map((r) => h('option', { value: r.id, selected: r.id === page.recipe }, `${r.name}${r.default ? ' · default' : ''}${r.edited ? ' · edited' : ''}`))),
                { plain: 'from Recipe Box (Prompts)', help: ['Images already checked keep the prompt they were checked with until you check them again. ',
                    h('a', { href: '#', onclick: (e) => { e.preventDefault(); App.tabs.recipes.open(page.recipe); } }, 'Open this prompt in Recipe Box'), '.'] }),
            h('div', { class: 'stack', style: 'margin-bottom:8px' },
                toggle('Think during the tag check', { checked: page.thinking.check, disabled: running, onchange: (e) => saveThinking({ check: e.target.checked }) }),
                toggle('Think when applying tag notes', { checked: page.thinking.notes, disabled: running, onchange: (e) => saveThinking({ notes: e.target.checked }) })),
            h('p', { class: 't-help', style: 'margin-bottom:16px' }, 'Both on is the decided method; both off is the middle option, the fallback.'),
            page.thinking_control ? null : notice('warn', 'The app cannot switch thinking for each request yet.',
                'Click "Test connection" in Candy Shop (Connect) with the model loaded. Until then the model thinks or not as LM Studio is set; each result says whether thinking was seen.'),
            field('Which images', segmented([['new', `New or out of date (${c.to_check})`], ['failed', `No answer (${page.images.filter((r) => r.checked && r.failed).length})`], ['all', `Every tagged image (${c.tagged})`]], scope, (value) => { scope = value; }, { label: 'Which images', disabled: running }),
                { help: '"No answer" takes only the images where the model\'s reply could not be read, most often because it used all its thinking room.' }),
            checkSlot,
            h('div', { class: 'card-foot' }, go,
                h('span', { class: 'push' },
                    h('a', { href: '/api/tags/export', title: 'Every image\'s tags, the replies, your notes and the final lists, for you or another model to read' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                    h('a', { href: '/api/tags/export?format=json', title: 'The same, with every request, for a script or a model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')))));
    }

    // One small box per request in flight, like the Taste Test's.
    function liveView() {
        const job = page.job || {};
        if (job.state !== 'running') return job.message ? notice(job.state === 'failed' ? 'error' : job.state === 'stopped' ? 'info' : 'ok', job.message) : null;
        const what = job.kind === 'notes' ? 'tag notes applied' : 'images checked';
        return h('div', { class: 'well', role: 'status', style: 'margin-bottom:8px' },
            h('div', { class: 'progress' },
                h('div', { class: 'progress-top' }, h('span', null, `${job.done} of ${job.total} ${what}`), h('span', { class: 't-meta' }, `${(job.in_flight || []).length} in flight, up to ${job.at_once} at once`)),
                h('div', { class: 'progress-bar' }, h('i', { style: `width:${job.total ? (job.done / job.total) * 100 : 0}%` }))),
            (job.in_flight || []).map((card) => h('div', { class: 'labels-flight' },
                h('div', { class: 't-meta' }, h('b', null, card.rel), ` · ${card.seconds} s`, card.thinking && !card.text ? ' · thinking' : ''),
                card.text ? h('pre', null, card.text.slice(-300)) : card.thinking ? h('pre', { class: 'labels-thinking' }, card.thinking.slice(-300)) : null)),
            pollingNote());
    }

    function refreshLive() {
        if (checkSlot && checkSlot.isConnected) checkSlot.replaceChildren(liveView());
        updateFoot();
    }

    function jarsCard() {
        const lists = page.lists;
        const busy = (page.tag_job || {}).state === 'running';
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Leave-Out Jars', h('span', { class: 't-plain' }, 'leave-out presets'))),
            h('p', { class: 't-help' }, 'Tags these keep out of every tag file the tagger writes. Hover over a jar to see its tags.'),
            page.jars.map((jar) => choice('checkbox', jar.name, { checked: jar.active, help: jar.why, title: (jar.tags || []).join(', '),
                onchange: (e) => saveDataset({ leave_out: { [jar.id]: e.target.checked } }) })),
            h('div', { class: 'card-section' },
                h('h3', null, 'This dataset\'s own lists'),
                field('Trigger word', h('input', { type: 'text', value: lists.trigger || '', placeholder: 'such as KountKandy', spellcheck: 'false',
                    onchange: (e) => changeTrigger(e.target) }), { plain: 'the made-up word for what the LoRA teaches',
                    help: 'It leads the tag files. It is never sent to the model, in the tag check or the caption step.' }),
                choice('checkbox', 'Put the trigger word first', { checked: lists.tags_trigger_first !== false,
                    onchange: (e) => saveDataset({ tags_trigger_first: e.target.checked }) }),
                field('Other tags to always put first', h('input', { type: 'text', value: lists.tags_first || '', placeholder: 'such as: masterpiece, best quality',
                    onchange: (e) => saveDataset({ tags_first: e.target.value }) })),
                field('Tags never to write', h('textarea', { rows: 2, value: lists.tags_never || '', placeholder: '* hair, * eyes',
                    onchange: (e) => saveDataset({ tags_never: e.target.value }) }), { help: '* stands for anything, so "* hair" leaves out every hair tag.' }),
                choice('checkbox', 'Drop the plain tag when a specific one is there', { checked: !!lists.tags_drop_general, help: 'dress, blue dress → blue dress',
                    onchange: (e) => saveDataset({ tags_drop_general: e.target.checked }) })),
            h('div', { class: 'card-foot' },
                h('button', { class: 'quiet', disabled: busy || !page.counts.tagged || lists.tags_locked,
                    title: lists.tags_locked ? 'The tag files are locked. Untick the lock to apply the lists.' : 'Takes out what the jars and lists keep out, in every tag file. This does not save your review: that is "Save to the tag files" under the review. The old tags stay in each image\'s history.',
                    onclick: (e) => act(e.target, async () => {
                        const result = await api('/api/tagger/apply', 'POST');
                        toast(result.changed ? `${plural(result.changed, 'tag file')} brought in line. Their tag checks are now out of date.` : 'Every tag file already follows the jars and lists.');
                        await load();
                        refreshAll();
                    }) }, 'Apply the jars and lists to the tag files')));
    }

    async function saveDataset(change) {
        await act(null, async () => {
            const saved = (await api('/api/dataset/settings', 'PUT', change)).settings;
            if (App.dataset.open) App.dataset.settings = saved;
            for (const key of Object.keys(page.lists)) if (key in saved) page.lists[key] = saved[key];
            if (change.leave_out) page.jars.forEach((jar) => { if (jar.id in change.leave_out) jar.active = change.leave_out[jar.id]; });
        });
    }

    // A new trigger word. You choose whether the tag files change too; the tag reviews follow the files, so no tag
    // check goes out of date. The old files stay in each image's history.
    async function changeTrigger(input) {
        const old = (page.lists.trigger || '').trim(), word = input.value.trim();
        if (word === old) return;
        await act(null, async () => {
            const front = page.lists.tags_trigger_first !== false;
            const ask = old ? `Change "${old}" to "${word || '(no trigger word)'}" in the tag files too?`
                : front && word ? `Put "${word}" in front of every tag file too?` : null;
            const files = !!ask && page.counts.tagged > 0 && confirm(`${ask}\n\nOK: the tag files and the tag reviews change; the old files stay in each image's history.\nCancel: only the word for new tag files changes.`);
            const result = await api('/api/tags/trigger', 'PUT', { trigger: word, files });
            page = result;
            if (App.dataset.open) App.dataset.settings.trigger = result.lists.trigger;
            if (result.locked) toast('The tag files are locked, so they were not changed. Untick the lock under the tagger\'s settings first.', true);
            else if (files) toast(`${plural(result.changed, 'tag file')} changed. The trigger word is now "${word}".`);
            else toast(word ? `The trigger word is now "${word}".` : 'This dataset has no trigger word now.');
            refreshAll();
        });
    }

    async function saveThinking(change) {
        await act(null, async () => {
            const data = await api('/api/tags/settings', 'PUT', change);
            page.thinking = data.thinking;
            App.settings.tag_thinking_check = data.thinking.check;
            App.settings.tag_thinking_notes = data.thinking.notes;
        });
    }

    // ---- The right column: the batch review --------------------------------------------------------

    // How tags are compared: "Red_Hair" and "red hair" are the same.
    const same = (text) => String(text).toLowerCase().replace(/_/g, ' ').split(/\s+/).filter(Boolean).join(' ');
    // A search can name alternatives: "hood or hood up" (or "hood | hood up") finds either.
    const terms = (text) => String(text).split(/\s+or\s+|\|/i).map(same).filter(Boolean);
    let queryTerms = [];
    const hit = (tagText) => queryTerms.some((q) => same(tagText).includes(q));
    function rowTags(row) {
        return [...row.tags_now, ...(row.final || []), ...(row.remove || []).map((r) => r.tag), ...(row.add || []).map((a) => a.tag), ...(row.unsure || [])];
    }
    function found(row) {
        return !queryTerms.length || queryTerms.some((q) => same(row.rel).includes(q)) || rowTags(row).some(hit);
    }

    function shown(row) {
        if (!found(row)) return false;
        if (showing === 'look') return needsLook(row);
        if (showing === 'notes') return row.checked && row.notes_state !== 'empty';
        return true;
    }

    function filterBar() {
        const c = counts();
        return segmented([['all', `All (${c.images})`], ['look', `Need a look (${c.need_look})`], ['notes', `With tag notes (${c.with_notes})`]], showing, (value) => {
            showing = value;
            localStorage.setItem('labelsShow', value);
            drawList(true);
        }, { label: 'Which images to show' });
    }

    // Find the images that have a tag (or part of one), or by file name. The tags it finds are marked.
    let searchCount = null;
    function searchBox() {
        const input = h('input', { type: 'search', value: query, placeholder: 'Find images by tag or file name. Put "or" between alternatives: hood or hood up',
            'aria-label': 'Find images by tag or file name', spellcheck: 'false',
            title: 'Finds images with a tag or file name that holds what you type. With "or" between them, any one of several: hood or hood up', oninput: debounce((e) => { query = e.target.value; queryTerms = terms(query); drawList(true); }, 150) });
        searchCount = h('span', { class: 't-meta' });
        return h('div', { class: 'tagrev-search' }, input, searchCount);
    }

    // A line above the list when the audit lost votes, so it is seen at once on a large batch.
    let lostSlot = null;
    function lostNote() {
        const lost = page.images.filter((row) => row.checked && row.votes_lost);
        if (!lost.length) return '';
        const votes = lost.reduce((n, row) => n + row.votes_lost, 0);
        return notice('warn', `${plural(lost.length, 'image')} lost ${plural(votes, 'vote')} in the audit.`,
            'A vote is lost when its reply cannot be read, most often because the model used all its thinking room and never answered. The votes that were read still decided. Raise "Thinking room" under "Thresholds for Hybrid B" and audit those images again; each one is marked in the list.');
    }

    // --- The mass stage: tags for many images at once --------------------------
    // By you (typed once, put on every image shown) or by the model (your own tags, each with its meaning, which it
    // puts on the images that show them). Both land in each image's FROM MASS ADD row.
    let massSlot = null, massText = '', findText = '', replaceText = '';
    const massRows = () => page.images.filter((row) => row.checked && shown(row));
    function massBlock() {
        const own = page.own, job = own.job || {}, running = job.state === 'running';
        const rows = massRows(), ids = rows.map((row) => row.id);
        const input = h('input', { type: 'text', value: massText, placeholder: 'such as: furry forehead, horn eyebrows', spellcheck: 'true', 'aria-label': 'Tags to add to the images shown',
            'data-focus': 'mass-add', oninput: (e) => { massText = e.target.value; }, onkeydown: (e) => { if (e.key === 'Enter') send('add'); } });
        const swap = () => act(null, async () => {
            if (!findText.trim()) { toast('Type the tag to find first.'); return; }
            const result = await api('/api/tags/mass', 'POST', { action: 'replace', find: findText, tags: replaceText, ids });
            page = result;
            const r = result.mass_result;
            toast(r.images ? `"${r.find}" ${r.tags.length ? `replaced with ${r.tags.join(', ')}` : 'taken out'} on ${plural(r.images, 'image')}.` : `None of the images shown has the tag "${r.find}".`);
            if (r.images) { findText = ''; replaceText = ''; }
            refreshAll(); drawMass();
        });
        const again = () => act(null, async () => {
            const result = await api('/api/tags/collapse', 'POST', { ids });
            page = result;
            const r = result.collapse_result;
            toast(r.changes ? `${plural(r.changes, 'tag')} collapsed on ${plural(r.images, 'image')}.` : 'Nothing to collapse: no tag on these images is covered by a more specific one.');
            refreshAll(); drawMass();
        });
        const send = (action) => act(null, async () => {
            if (!massText.trim()) { toast('Type the tags first, with a comma between them.'); return; }
            const result = await api('/api/tags/mass', 'POST', { tags: massText, ids, action });
            page = result;
            const r = result.mass_result;
            toast(r.changes ? `${action === 'remove' ? 'Took' : 'Put'} ${plural(r.tags.length, 'tag')} ${action === 'remove' ? 'off' : 'on'} ${plural(r.images, 'image')}.`
                : action === 'remove' ? 'None of those images had these as mass tags.' : 'Every image shown has those tags already.');
            if (r.changes && action === 'add') massText = '';
            refreshAll(); drawMass();
        });
        return h('div', { class: 'tagrev-mass' },
            h('div', { class: 'spread' }, h('span', null, h('b', null, 'Mass add'), h('span', { class: 't-plain' }, 'tags for many images at once')),
                h('span', { class: 't-meta' }, `${plural(rows.length, 'reviewed image')} shown`)),
            h('div', { class: 'row tagrev-mass-row' }, input,
                h('button', { class: 'quiet small', disabled: !rows.length, title: 'Adds these tags to every image in the list below. Use the search box or the filter first to add them to only some.', onclick: () => send('add') }, `Add to the ${plural(rows.length, 'image')} shown`),
                h('button', { class: 'ghost small', disabled: !rows.length, title: 'Takes these tags back off the images shown, where they came from a mass add', onclick: () => send('remove') }, 'Take back off')),
            h('p', { class: 't-meta' }, 'Commas separate tags. They show in each image\'s FROM MASS ADD row, where one click takes a tag off that image. Nothing is written to a tag file until you save.'),
            h('div', { class: 'row tagrev-mass-row' },
                h('input', { type: 'text', value: findText, placeholder: 'find this tag', spellcheck: 'true', 'aria-label': 'The tag to find', 'data-focus': 'mass-find', oninput: (e) => { findText = e.target.value; } }),
                h('input', { type: 'text', value: replaceText, placeholder: 'replace with (leave empty to only remove)', spellcheck: 'true', 'aria-label': 'The tags to put in its place', 'data-focus': 'mass-replace',
                    oninput: (e) => { replaceText = e.target.value; }, onkeydown: (e) => { if (e.key === 'Enter') swap(); } }),
                h('button', { class: 'quiet small', disabled: !rows.length, title: 'Where an image in the list below has the first tag, it is taken out and the second put in its place. The whole tag has to match: "hood" does not touch "hood up".', onclick: () => swap() }, `Replace on the ${plural(rows.length, 'image')} shown`)),
            h('p', { class: 't-meta' }, 'Find and replace swaps one tag for another (or for several, with commas). The old tag shows under REMOVE "by you" and the new one in FROM MASS ADD, so either can be undone with a click.'),
            h('div', { class: 'row tagrev-mass-row' },
                h('button', { class: 'quiet small', disabled: !rows.length, title: 'Runs the collapse once more on the images in the list below, with the pairs under "Thresholds for Hybrid B"', onclick: () => again() }, `Collapse again on the ${plural(rows.length, 'image')} shown`),
                h('span', { class: 't-meta' }, 'After your edits: takes out a general tag that a more specific one now covers, such as "hood" beside "hood up". They go to each image\'s "Collapsed" fold-out, where a click puts one back.')),
            toggle('Think while placing your own tags and the styles', { checked: page.thinking.mass, disabled: page.own.busy, onchange: async (e) => { await saveThinking({ mass: e.target.checked }); drawMass(); },
                title: 'Off is faster and cannot run out of thinking room on a long list. It is its own switch; the audit keeps its own.' }),
            listFold('own', rows, ids), listFold('style', rows, ids));
    }
    // One list the model places: your own tags, or the styles. The two are asked apart, each with its own prompt,
    // so a request never mixes them, and each has its own row in the review.
    const MASS_LISTS = {
        own: { part: 'own', setting: 'own_tags', recipe: 'own_recipe', keep: 'labels-own-tags', title: 'Your own tags, placed by the model', label: 'Your own tags', rows: 4,
            placeholder: 'horn eyebrows: small horns or spikes where the eyebrows would be\nfurry forehead: short fur drawn on the forehead',
            intro: 'For tags of your own that no tagger knows. Write one per line as "tag: what it means". The model looks at each reviewed image and adds a tag only where the image shows what the meaning says; a tag it cannot see is left off. ',
            help: 'Say what to look for and where: "white dragon tail: a long furry white tail, visible behind or beside her". Changing a line makes the earlier answers out of date.' },
        style: { part: 'styles', setting: 'style_tags', recipe: 'style_recipe', keep: 'labels-style-tags', title: 'Styles, placed by the model', label: 'Style tags', rows: 8,
            placeholder: 'flat color: flat fills of color with little or no shading or gradients.',
            intro: 'For style tags the taggers tend to skip, such as "anime coloring" or "toon (style)", so a look has a tag of its own to attach to. One per line as "tag: what it means". The model looks at each reviewed image and adds the styles that fit the whole image, in the STYLES row. A style the image already has from the taggers is not added a second time. ',
            help: 'Take out the lines this dataset cannot need: fewer tags means fewer wrong answers. Changing a line makes the earlier answers out of date.' },
    };
    function listFold(which, rows, ids) {
        const kind = MASS_LISTS[which], own = page[kind.part], job = own.job || {}, running = job.state === 'running', busy = own.busy;
        const save = (value) => act(null, async () => { await saveDataset({ [kind.setting]: value }); await load(); drawMass(); });
        const typed = h('textarea', { rows: kind.rows, value: page.lists[kind.setting] || '', spellcheck: 'true', placeholder: kind.placeholder,
            'aria-label': `${kind.label} and what each means`, 'data-focus': kind.setting, onchange: (e) => save(e.target.value) });
        const ask = (scope, only) => act(null, async () => {
            page = await api('/api/tags/own', 'POST', only ? { ids: only, list: which } : { scope, list: which });
            watch(); drawMass();
        });
        const starting = which === 'style' && (page.lists.style_tags || '').trim() !== (own.starting_list || '').trim();
        return h('details', { keep: kind.keep }, h('summary', null, kind.title, own.items.length ? h('span', { class: 't-plain' }, `${plural(own.items.length, 'tag')} written`) : null),
            h('p', { class: 't-help' }, kind.intro,
                `Each image is asked ${own.votes === 1 ? 'once' : `${own.votes} times and the majority decides`} (the audit's "Votes" setting).`),
            field(kind.label, typed, { plain: 'one per line', help: kind.help }),
            own.recipes.length > 1 ? field('Prompt', h('select', { disabled: busy, onchange: (e) => act(null, async () => { await saveDataset({ [kind.recipe]: e.target.value }); await load(); drawMass(); }) },
                own.recipes.map((r) => h('option', { value: r.id, selected: r.id === own.recipe }, `${r.name}${r.edited ? ' · edited' : ''}`)))) : null,
            running ? h('div', { class: 'progress', role: 'status' },
                h('div', { class: 'progress-top' }, h('span', null, `${job.done} of ${job.total} images asked, ${plural(job.added, 'tag')} added`, job.failed ? `, ${job.failed} need a look` : ''),
                    h('span', { class: 't-meta' }, job.stopping ? 'Stopping: the requests in flight finish.' : (job.now || []).slice(0, 3).join(', '))),
                h('div', { class: 'progress-bar' }, h('i', { style: `width:${job.total ? (job.done / job.total) * 100 : 0}%` })))
                : job.message ? notice(job.state === 'failed' ? 'error' : job.state === 'stopped' ? 'info' : 'ok', job.message) : null,
            h('div', { class: 'row' },
                running ? h('button', { class: 'quiet', disabled: job.stopping, onclick: () => act(null, async () => { page = await api('/api/tags/stop', 'POST'); drawMass(); }) }, job.stopping ? 'Stopping…' : 'Stop')
                    : [h('button', { disabled: busy || !own.items.length || !own.to_do, title: busy ? 'The other list is being placed. Wait for it to finish.' : '', onclick: () => ask('new') }, `Ask the model (${plural(own.to_do, 'image')})`),
                        h('button', { class: 'quiet small', disabled: busy || !own.items.length || !rows.length, title: 'Asks again about every image in the list below', onclick: () => ask('all', ids) }, `Ask again about the ${plural(rows.length, 'image')} shown`)],
                h('button', { class: 'ghost small', title: 'Try the list on a few images first; no review is changed', onclick: () => App.tabs.bench.tryOwnTags(which) }, 'Try it in Taste Test'),
                starting ? h('button', { class: 'ghost small', disabled: busy, title: 'Puts back the twenty-five style tags the app starts with, in place of what is written here', onclick: () => save(own.starting_list) }, 'Put the starting list back') : null));
    }
    function drawMass() { if (massSlot && massSlot.isConnected) keepFocus(massSlot, () => massSlot.replaceChildren(massBlock())); }

    function showOwn(row, which = 'own') {
        act(null, async () => {
            const d = await api(`/api/tags/${row.id}/own?list=${which}`);
            const name = which === 'style' ? 'Styles' : 'Your own tags';
            overlay(h('div', { class: 'modal' },
                h('h2', null, `${name}: `, row.rel),
                h('p', { class: 'hint', style: 'margin:6px 0 12px' }, `${d.model}, prompt "${d.prompt || name}". It was sent this one image and the text below; nothing from any other image is in it.`),
                h('h3', null, 'The message sent after the image'), h('pre', { class: 'payload' }, d.message || ''),
                (d.votes || []).map((v, n) => [h('h3', { style: 'margin-top:12px' }, `Vote ${n + 1}`, h('span', { class: 't-plain' }, v.error ? 'could not be read' : `present: ${(v.present || []).join(', ') || 'none'} · ${v.seconds} s`)),
                    v.error ? notice('warn', v.error) : null, h('pre', { class: 'payload' }, v.reply || '(no reply)'),
                    v.reasoning ? h('details', null, h('summary', { class: 'hint' }, 'Thinking'), h('pre', { class: 'payload' }, v.reasoning)) : null])), { center: true });
        });
    }

    function reviewCard() {
        listSlot = h('div', { class: 'tagrev-list' });
        footSlot = h('div', { class: 'card-foot tagrev-foot' }, ...footParts());
        filterSlot = h('div', null, filterBar());
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Tag review', h('span', { class: 't-plain' }, 'step 3, every image as the model sorted its tags')), filterSlot),
            h('p', { class: 't-help' }, 'Click a kept tag to take it out, a removed one to put it back. Where the model got it wrong, write tag notes under the hint, then send them all with the button at the bottom.'),
            searchBox(),
            massSlot = h('div', null, massBlock()),
            lostSlot = h('div', null, lostNote()),
            listSlot, footSlot);
    }

    // The send button is made once and only updated after that: a save that lands between pressing and
    // releasing the mouse must not swap the button out from under the click.
    let sendButton = null, saveButton = null, footText = null, footProgress = null;
    function footParts() {
        sendButton = h('button', { onclick: () => act(null, async () => {
            sendButton.disabled = true;
            try {
                await flushNotes();
                page = await api('/api/tags/adjust', 'POST');
                watch();
                refreshAll();
            } finally { updateFoot(); }
        }) }, 'Review and adjust tags');
        saveButton = h('button', { class: 'quiet', onclick: () => saveTags(null) }, 'Save to the tag files');
        footText = h('span', { class: 't-help' });
        footProgress = h('div', { class: 'tagrev-progress' });
        updateFoot();
        return [footProgress, sendButton, saveButton, footText,
            h('span', { class: 'push' },
                h('a', { href: '/api/tags/export', title: 'Every image\'s tags, the replies, your notes, what they changed and the final lists, for you or another model to read' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Export (.md)')),
                h('a', { href: '/api/tags/export?format=json', title: 'The same, with every request, for a script or a model' }, h('button', { class: 'ghost small', tabindex: -1 }, 'Full (.json)')))];
    }

    // The button, its line and, while the model works, a progress bar: the foot stays in view while you scroll.
    function updateFoot() {
        if (!sendButton) return;
        const c = counts(), job = page.job || {};
        const running = job.state === 'running';
        sendButton.disabled = running || !c.notes_waiting;
        // One main button: sending tag notes while there are some, then saving the reviewed tags.
        sendButton.className = c.notes_waiting || !c.to_save ? '' : 'quiet';
        saveButton.className = c.notes_waiting || !c.to_save ? 'quiet' : '';
        saveButton.disabled = running || !c.to_save;
        saveButton.textContent = c.to_save ? `Save to the tag files (${c.to_save})` : 'Save to the tag files';
        footText.textContent = running ? (job.stopping ? 'Stopping after the ones in flight…' : '')
            : c.notes_waiting ? `${plural(c.notes_waiting, 'image')} with new tag notes. Each goes to that image's own chat; the rest stay as they are.`
                : c.to_save ? `${plural(c.to_save, 'reviewed list')} not in the tag files yet.`
                    : job.kind === 'notes' && job.message ? job.message
                        : 'Write tag notes under an image\'s hint, then press "Review and adjust tags" to send them all at once.';
        if (!running) { footProgress.replaceChildren(); footProgress.hidden = true; return; }
        footProgress.hidden = false;
        const flying = (job.in_flight || []).map((card) => card.rel).join(', ');
        footProgress.replaceChildren(h('div', { class: 'progress' },
            h('div', { class: 'progress-top' },
                h('span', null, `${job.kind === 'notes' ? 'Applying tag notes' : 'Checking tags'}: ${job.done} of ${job.total}`),
                h('span', { class: 't-meta' }, flying ? `now: ${flying}` : 'getting ready…')),
            h('div', { class: 'progress-bar' }, h('i', { style: `width:${job.total ? (job.done / job.total) * 100 : 0}%` }))),
            App.polling ? h('p', { class: 't-meta', style: 'margin-top:4px' }, 'Live updates are not reaching this page, so it checks every 2 seconds.') : null);
    }

    // Save every tag notes box that has changed and wait for all of them, so nothing typed is left behind.
    async function flushNotes() {
        for (const area of $$('textarea[data-notes]', panel)) {
            const id = Number(area.dataset.notes), row = page.images.find((r) => r.id === id);
            if (row && area.value.trim() !== (row.notes || '').trim()) await saveNotes(id, area.value);
        }
        await Promise.all([...pendingSaves]);
    }

    function saveNotes(id, text) {
        const saving = api(`/api/tags/${id}/notes`, 'PUT', { text }).then((view) => {
            if ((drafts.get(id) || '').trim() === (view.notes || '').trim()) drafts.delete(id);
            updateRow(view);
        }).catch((err) => toast(err.message, true));
        pendingSaves.add(saving);
        saving.finally(() => pendingSaves.delete(saving));
        return saving;
    }

    function updateRow(view) {
        const at = page.images.findIndex((r) => r.id === view.id);
        if (at >= 0) page.images[at] = view;
        drawList(false);
        updateFoot();
        if (filterSlot) filterSlot.replaceChildren(filterBar());
    }

    // Write reviewed lists into the tag files: all of them, or one image's.
    function saveTags(ids) {
        return act(null, async () => {
            const n = ids ? ids.length : counts().to_save;
            const locked = page.lists.tags_locked ? ' Your tag files are locked against automatic changes; saving your review is your own step, so it writes them anyway.' : '';
            if (!ids && !confirm(`Write the reviewed tags of ${plural(n, 'image')} into ${n === 1 ? 'its tag file' : 'their tag files'} (picture.txt)? Each old tag file stays in that image's history.${locked}`)) return;
            const result = await api('/api/tags/save', 'POST', ids ? { ids } : {});
            const { saved, unchanged, out_of_date: stale } = result;
            page = result;
            refreshAll();
            toast(`${plural(saved, 'tag file')} saved` + (unchanged ? `, ${unchanged} already up to date` : '')
                + (stale.length ? `. Left alone because they are out of date: ${stale.join(', ')}. Check those again first.` : '.'), stale.length > 0);
        });
    }

    function hand(id, action, tag) {
        act(null, async () => updateRow(await api(`/api/tags/${id}/hand`, 'POST', { action, tag })));
    }

    // A tag you can click. Enter and Space work too, because it is a button.
    // Every tag drawn for an image carries its text, so the image's own search box can find it.
    const mark = (el, tagText) => { el.dataset.tag = same(tagText); if (hit(tagText)) el.classList.add('hit'); return el; };

    // Each image's own search: what was typed for it, kept while the page is open. Tags that match are lit, the
    // others are dimmed, and a fold-out with a match in it opens.
    const finds = new Map();
    function applyFind(block, id) {
        const typed = terms(finds.get(id) || '');
        const tags = [...block.querySelectorAll('[data-tag]')];
        let found = 0;
        for (const el of tags) {
            const yes = typed.some((q) => el.dataset.tag.includes(q));
            el.classList.toggle('found', yes);
            el.classList.toggle('dim', !!typed.length && !yes);
            if (yes) { found += 1; const fold = el.closest('details'); if (fold) fold.open = true; }
        }
        const count = block.querySelector('.tagrev-find .t-meta');
        if (count) count.textContent = typed.length ? (found ? `${plural(found, 'tag')} found` : 'no tag here has that') : '';
    }
    function findBox(row) {
        const input = h('input', { type: 'search', value: finds.get(row.id) || '', placeholder: 'Find a tag in this image (hood or hood up)', spellcheck: 'false',
            'aria-label': `Find a tag in ${row.rel}`, 'data-focus': `find-${row.id}`,
            oninput: (e) => { if (e.target.value.trim()) finds.set(row.id, e.target.value); else finds.delete(row.id); applyFind(e.target.closest('.tagrev'), row.id); } });
        return h('div', { class: 'tagrev-find' }, input, h('span', { class: 't-meta' }));
    }
    const kept = (row, item) => mark(keptTag(row, item), item.tag);
    const keptTag = (row, item) => {
        const out = () => hand(row.id, 'out', item.tag);
        if (item.how === 'unsure') return chip('info', `? ${item.tag}`, { title: 'Kept, but the model is unsure of it. Click to take it out.', onclick: out });
        if (item.how === 'unplaced') return chip('warn', item.tag, { title: 'The model did not place this tag, so it was kept. Click to take it out.', onclick: out });
        if (item.how === 'back') return chip('ok', item.tag, { title: 'You put this back. Click to take it out again.', onclick: out });
        if (item.how === 'held') return chip('info', [item.tag, h('span', { class: 'plain' }, 'trigger word')], { title: 'The trigger word is never sent to the model, so it always stays. Click to take it out.', onclick: out });
        return tag(item.tag, { class: 'clickable', title: `${because(row, item.tag)}Click to take this tag out`, onclick: out });
    };
    // For a hybrid review: why a tag is where it is, and what each tagger gave it.
    const TAGGERS = { pixai: 'PixAI', canary: 'Canary', convnext: 'ConvNeXtV2' };
    function because(row, tagText) {
        const hy = row.hybrid;
        if (!hy) return '';
        const votes = hy.votes[tagText] || {};
        const scores = Object.keys(TAGGERS).filter((m) => m in votes).map((m) => `${TAGGERS[m]} ${Math.round(votes[m] * 100)}%`).join(', ');
        const why = hy.by[tagText] || hy.why[tagText];
        const code = (hy.route || {})[tagText];
        return why ? `${why[0].toUpperCase()}${why.slice(1)}${scores ? ` (${scores})` : ''}${code ? ` [${code}]` : ''}. ` : '';
    }
    const byWhom = (row, item) => (row.hybrid && item.by === 'check'
        ? (!row.hybrid.by[item.tag] ? 'by the taggers' : row.hybrid.by[item.tag].startsWith('collapsed') ? 'collapsed' : 'by the audit') : BY[item.by]);

    function fieldsView(row) {
        const line = (name, items, title) => h('div', { class: 'tagrev-row' },
            h('span', { class: 'tagrev-name', title }, name),
            h('div', { class: 'chips' }, items.length ? items : h('span', { class: 't-meta' }, 'none')));
        // What went, by who took it out. Only the model's removals (and your own) are in the REMOVE line; what code
        // took out sits in fold-outs under it, since those need no checking.
        const covered = (item) => (item.by === 'collapsed' && (row.collapsed || {})[item.tag] ? `Collapsed again after your edits: covered by "${row.collapsed[item.tag]}". ` : '');
        const goneChip = (item) => mark(chip('bad', [h('s', null, item.tag), h('span', { class: 'plain' }, byWhom(row, item))], { title: `${covered(item) || because(row, item.tag)}Click to put this tag back`, onclick: () => hand(row.id, item.by === 'collapsed' ? 'add' : 'back', item.tag) }), item.tag);
        const who = (item) => (item.by === 'collapsed' ? 'collapsed' : row.hybrid && item.by === 'check' ? (!row.hybrid.by[item.tag] ? 'taggers' : row.hybrid.by[item.tag].startsWith('collapsed') ? 'collapsed' : 'model') : 'model');
        const gone = { model: row.remove.filter((i) => who(i) === 'model'), collapsed: row.remove.filter((i) => who(i) === 'collapsed'), taggers: row.remove.filter((i) => who(i) === 'taggers') };
        return h('div', { class: 'tagrev-fields' },
            line('KEEP', row.keep.map((item) => kept(row, item)), 'The tags that stay'),
            line('ADD', row.add.map((item) => mark(chip('info', [`+ ${item.tag}`, h('span', { class: 'plain' }, byWhom(row, item))], { title: `${because(row, item.tag)}Click to take this tag out`, onclick: () => hand(row.id, 'out', item.tag) }), item.tag)), 'New tags'),
            row.mass.length || row.mass_run ? line('FROM MASS ADD', row.mass.map((item) => mark(chip('info', [`+ ${item.tag}`, h('span', { class: 'plain' }, item.by === 'model' ? 'by the model' : 'by you')],
                { title: `${item.by === 'model' ? 'The model saw this one of your own tags in the image.' : 'You added this with a mass add.'} Click to take it off this image`, onclick: () => hand(row.id, 'out', item.tag) }), item.tag)),
                'Tags put on many images at once: by you, or by the model from your own tags') : null,
            row.mass_run ? h('p', { class: 't-meta tagrev-massrun' },
                row.mass_run.error ? chip('warn', 'needs a look', { title: row.mass_run.error }) : null, row.mass_run.error ? ' ' : null,
                `The model was asked about ${plural((row.mass_run.asked || []).length, 'tag')} of yours and saw ${(row.mass_run.present || []).length}`,
                row.mass_run.votes_lost ? ` · ${row.mass_run.votes_lost} of ${row.mass_run.votes_asked} votes lost` : '',
                row.mass_run.stale ? ' · your list has changed since' : '', ' ',
                h('button', { class: 'ghost small', onclick: () => showOwn(row) }, 'What the model saw')) : null,
            row.styles.length || row.style_run ? line('STYLES', row.styles.map((item) => mark(chip('info', [`+ ${item.tag}`, h('span', { class: 'plain' }, 'by the model')],
                { title: 'The model judged that this style fits the image. Click to take it off this image', onclick: () => hand(row.id, 'out', item.tag) }), item.tag)),
                'Style tags the model placed from your Styles list') : null,
            row.style_run ? h('p', { class: 't-meta tagrev-massrun' },
                row.style_run.error ? chip('warn', 'needs a look', { title: row.style_run.error }) : null, row.style_run.error ? ' ' : null,
                `The model was asked about ${plural((row.style_run.asked || []).length, 'style')} and saw ${(row.style_run.present || []).length}`,
                (row.style_run.already || []).length ? ` · already in the tags, so not added again: ${row.style_run.already.join(', ')}` : '',
                row.style_run.votes_lost ? ` · ${row.style_run.votes_lost} of ${row.style_run.votes_asked} votes lost` : '',
                row.style_run.stale ? ' · your list has changed since' : '', ' ',
                h('button', { class: 'ghost small', onclick: () => showOwn(row, 'style') }, 'What the model saw')) : null,
            line('REMOVE', gone.model.map(goneChip), row.hybrid ? 'Taken out by the model, by your notes or by you. These are the ones worth checking.' : 'The tags that go'),
            gone.collapsed.length ? h('details', { class: 'tagrev-fold', keep: `labels-collapsed-${row.id}` }, h('summary', { class: 't-help' }, `Collapsed into a more specific tag (${gone.collapsed.length})`),
                h('p', { class: 't-meta' }, 'Taken out by code, not by the model: a kept tag already says it, such as "skirt" beside "pleated skirt" or "hood" beside "hood up". Click one to put it back.'),
                h('div', { class: 'chips', style: 'margin-top:8px' }, gone.collapsed.map(goneChip))) : null,
            gone.taggers.length ? h('details', { class: 'tagrev-fold', keep: `labels-bytaggers-${row.id}` }, h('summary', { class: 't-help' }, `Taken out by the taggers' votes (${gone.taggers.length})`),
                h('p', { class: 't-meta' }, 'Taken out by code, not by the model: the three taggers did not back it. Click one to put it back.'),
                h('div', { class: 'chips', style: 'margin-top:8px' }, gone.taggers.map(goneChip))) : null,
            row.hybrid ? null : line('UNSURE', row.unsure.map((t) => mark(tag(t), t)), 'Tags the model kept but is unsure of'),
            row.hybrid ? hybridFacts(row) : null);
    }

    // What a hybrid review adds: how the list was made, and the weak lone tags code left out (click one to add it).
    function hybridFacts(row) {
        const hy = row.hybrid, c = hy.counts;
        const secs = Object.values(hy.tagger_seconds || {}).reduce((a, x) => a + x, 0);
        const final = new Set(row.final.map(same));
        const dropped = hy.dropped.filter((d) => !final.has(same(d.tag)));
        return h('div', null,
            h('p', { class: 't-meta', style: 'margin-top:8px' }, `${c.keep} agreed on by the taggers and ${c.meta} kept as names or metadata, not sent to the model · ${c.audit + c.conflict + c.framing + (c.gaze || 0)} sent to the model · taggers ${Math.round(secs * 10) / 10} s. Hover over a tag to see why it is where it is.`),
            Object.keys(hy.conflicts || {}).length ? h('p', { class: 't-meta' }, 'Pick-one questions: ', Object.entries(hy.conflicts).map(([name, tags]) => `${name} (${tags.join(', ')})`).join('; ')) : null,
            (hy.filtered || []).length ? h('details', { keep: `labels-filtered-${row.id}` }, h('summary', { class: 't-help' }, `Taken out by a rule before the vote (${hy.filtered.length})`),
                h('div', { class: 'chips', style: 'margin-top:8px' }, hy.filtered.map((f) => mark(tag(f.tag, { class: 'taste-below', title: `${f.why}. ${Object.entries(f.votes).map(([m, s]) => `${TAGGERS[m]} ${Math.round(s * 100)}%`).join(', ')}` }), f.tag)))) : null,
            dropped.length ? h('details', { keep: `labels-dropped-${row.id}` }, h('summary', { class: 't-help' }, `Left out by code as weak lone tags (${dropped.length})`),
                h('div', { class: 'chips', style: 'margin-top:8px' }, dropped.map((d) => mark(tag(d.tag, { class: 'clickable taste-below', title: `${d.why}. Click to add it.`, onclick: () => hand(row.id, 'add', d.tag) }), d.tag)))) : null);
    }

    function notesChanged(row) {
        if (!row.notes_round || row.notes_failed || !row.changed_by_notes) return null;
        const { added, removed } = row.changed_by_notes;
        if (!added.length && !removed.length) return notice('warn', 'Your tag notes changed nothing.', 'Read the reply with "Notes request", or change the notes and send them again.');
        return h('div', { class: 'tagrev-row' }, h('span', { class: 'tagrev-name', title: 'What the reply to your tag notes changed, against the first check' }, 'NOTES'),
            h('div', { class: 'chips' }, added.map((t) => chip('ok', `added ${t}`)), removed.map((t) => chip('bad', `removed ${t}`))));
    }

    function problems(row) {
        const out = [];
        if (row.check && row.check.error) out.push(notice('warn', row.hybrid ? 'The audit needs a look.' : 'The tag check needs a look.', row.check.error));
        if (row.notes_failed) out.push(notice('warn', 'The reply to your tag notes needs a look.', `${row.notes_round.error || ''} The first check's answer is still in force.`));
        if ((row.unplaced || []).length) out.push(notice('warn', 'Not placed by the model, so kept:', row.unplaced.join(', ')));
        if ((row.problems || []).length) out.push(notice('info', 'What the app did with the reply:', row.problems.join(' ')));
        if (row.stale) out.push(notice('warn', `Out of date: ${row.stale} since the ${row.hybrid ? 'audit' : 'check'}.`, `${row.hybrid ? 'Run "Tag and audit" again' : 'Check the tags again'} to bring it up to date. Nothing is redone by itself.`));
        return out;
    }

    function roundMeta(row, which) {
        const sent = which === 'notes' ? row.notes_round : row.check;
        if (!sent) return null;
        const followed = !!sent.thinking === !!sent.thought;
        const asked = which === 'notes' || !row.hybrid || row.hybrid.counts.audit + row.hybrid.counts.conflict + row.hybrid.counts.framing > 0 || row.system === 'hybrid-b';
        if (!asked) return [h('span', { class: 't-meta' }, `${SYSTEM_NAMES[row.system]}: every tag was agreed on, so the model was not asked`)];
        return [h('span', { class: 't-meta' }, `${which === 'notes' ? 'Notes' : row.hybrid ? 'Audit' : 'Check'}: ${sent.seconds} s, thinking ${sent.thinking ? 'on' : 'off'}${which === 'notes' ? '' : `, ${row.hybrid ? SYSTEM_NAMES[row.system] : row.recipe}`}`),
            followed ? null : chip('warn', sent.thinking ? 'no thinking seen' : 'thought anyway', { title: 'Thinking did not follow the switch. Click "Test connection" in Candy Shop (Connect), or set thinking in LM Studio.' }),
            h('button', { class: 'ghost small', onclick: () => showRequest(row, which) }, which === 'notes' ? 'Notes request' : 'Request')];
    }

    function statusChips(row) {
        if (!row.checked) return [tag(row.tags_now.length ? 'not checked' : 'no tag file')];
        const out = [];
        if (row.failed || row.notes_failed) out.push(chip('warn', 'needs a look'));
        else out.push(chip('ok', row.notes_round ? 'notes applied' : row.hybrid ? 'audited' : 'checked'));
        if (row.system !== 'classic') out.push(tag(SYSTEM_NAMES[row.system]));
        if (row.stale) out.push(chip('warn', 'out of date'));
        if (row.votes_lost) out.push(chip('warn', `${row.votes_lost} of ${row.votes_asked} votes lost`, { title: 'That many of the audit\'s votes could not be read, most often because the model used all its thinking room and never answered. The votes that were read decided. Raise "Thinking room" under "Thresholds for Hybrid B", then audit this image again.' }));
        if (row.notes_state === 'unsent') out.push(chip('info', 'notes not sent'));
        if (row.notes_state === 'changed') out.push(chip('info', 'notes changed'));
        if (!row.stale) out.push(row.in_file ? tag('in the tag file', { title: row.saved_at ? `Saved ${new Date(row.saved_at * 1000).toLocaleString()}` : 'The tag file already holds this list.' })
            : chip('info', 'not saved yet', { title: 'The tag file still holds the old list. Save to write this one into it.' }));
        out.push(tag(plural(row.final.length, 'tag')));
        return out;
    }

    function notesBox(row) {
        const status = { empty: 'what to change, in plain words', unsent: 'not sent yet', changed: 'changed since sent: sending again redoes the correction', sent: 'sent' }[row.notes_state];
        const area = keepSaved(h('textarea', { rows: 2, value: drafts.has(row.id) ? drafts.get(row.id) : row.notes || '', 'data-notes': row.id, 'data-focus': `notes-${row.id}`,
            placeholder: 'remove apron, she wears a shrine maiden outfit; add slit pupils',
            // The button below counts what you type at once; the notes themselves are saved when you click away.
            oninput: (e) => { drafts.set(row.id, e.target.value); updateFoot(); } }), (text) => saveNotes(row.id, text));
        return field('Tag notes', area, { plain: status, attrs: { class: 'tagrev-notes' } });
    }

    function addByHand(row) {
        const typing = tagInput({ imageId: row.id, label: `Add a tag to ${row.rel}`, attrs: { 'data-focus': `add-${row.id}` },
            onpick: (tagText) => hand(row.id, 'add', tagText) });
        return h('div', { class: 'row tagrev-add' }, typing.box, h('button', { class: 'quiet small', onclick: () => typing.take() }, 'Add'));
    }

    function pictureSize(id) {
        const image = ((App.dataset || {}).images || []).find((i) => i.id === id);
        return image && image.width && image.height ? { width: image.width, height: image.height } : {};
    }

    function imageBlock(row) {
        const block = imageParts(row);
        applyFind(block, row.id);
        return block;
    }

    function imageParts(row) {
        return h('div', { class: 'tagrev', 'data-id': row.id },
            h('img', { class: 'tagrev-pic', src: thumbUrl(row.id), loading: 'lazy', alt: row.rel, title: 'Click to see the image at full size', onclick: () => viewImage(row.id, row.rel), ...pictureSize(row.id) }),
            h('div', { class: 'tagrev-body' },
                h('div', { class: 'tagrev-head' }, h('b', null, row.rel), h('div', { class: 'chips' }, statusChips(row))),
                row.checked || row.tags_now.length ? findBox(row) : null,
                h('div', { class: 'row tagrev-meta' }, roundMeta(row, 'check'), roundMeta(row, 'notes'),
                    row.checked && !row.stale && !row.in_file ? h('button', { class: 'ghost small', title: 'Write this image\'s reviewed tags into its tag file', onclick: () => saveTags([row.id]) }, 'Save to tag file') : null),
                hintBox(row.id, row.note, () => refreshSoon(), { class: 'tagrev-hint', 'data-focus': `hint-${row.id}` }),
                row.checked ? fieldsView(row)
                    : h('div', null, h('p', { class: 't-help', style: 'margin-bottom:8px' }, row.tags_now.length ? 'Not checked yet. Its tag file:'
                        : page.system === 'classic' ? 'No tag file yet. Tag the images first.' : 'Not tagged yet. Click "Tag and audit" on the left.'),
                        h('div', { class: 'chips' }, row.tags_now.map((t) => mark(tag(t), t)))),
                row.checked ? notesChanged(row) : null,
                row.checked ? problems(row) : null,
                row.checked ? addByHand(row) : null,
                row.checked ? notesBox(row) : null));
    }

    // Redraw only the images that changed. A box you are typing in is never redrawn under you; if focus was
    // in a redrawn image, it comes back to the same box.
    function drawList(all) {
        if (!listSlot) return;
        if (lostSlot && lostSlot.isConnected) lostSlot.replaceChildren(lostNote());
        drawMass();
        const rows = page.images.filter(shown);
        const active = document.activeElement;
        // Only a text box you are writing in holds its image back; a clicked tag or the add box may be redrawn.
        const holder = active && active.tagName === 'TEXTAREA' && listSlot.contains(active) ? active.closest('.tagrev') : null;
        const keep = new Set();
        const nodes = rows.map((row) => {
            keep.add(row.id);
            const sig = JSON.stringify(row) + query;
            const known = blocks.get(row.id);
            if (known && known.sig === sig && !all) return known.el;
            if (known && holder === known.el && !all) return known.el;      // being typed in: leave it be for now
            const el = imageBlock(row);
            blocks.set(row.id, { el, sig });
            return el;
        });
        for (const id of [...blocks.keys()]) if (!keep.has(id)) blocks.delete(id);
        const focusKey = active && active.closest && active.closest('[data-focus]') ? active.closest('[data-focus]').dataset.focus || active.dataset.focus : active && active.dataset ? active.dataset.focus : null;
        const y = window.scrollY;
        listSlot.replaceChildren(...(nodes.length ? nodes : [h('p', { class: 't-help' },
            queryTerms.length ? 'No image here has a tag or file name with those words.' : showing === 'all' ? 'No images in this folder.' : 'No image here right now.')]));
        if (searchCount) searchCount.textContent = queryTerms.length ? `${plural(rows.length, 'image')} found` : '';
        if (window.scrollY !== y) window.scrollTo(0, y);
        if (focusKey && !listSlot.contains(active)) {
            const again = $(`[data-focus="${focusKey}"]`, listSlot);
            const target = again && (again.matches('input, textarea') ? again : $('textarea, input', again));
            if (target) target.focus();
        }
    }

    function showRequest(row, which) {
        act(null, async () => {
            const data = await api(`/api/tags/${row.id}/request?which=${which}`);
            const said = (data.body.messages || []).map((m) => {
                const text = typeof m.content === 'string' ? m.content : m.content.map((p) => (p.type === 'text' ? p.text : '[the image]')).join('\n');
                return h('div', { style: 'margin-bottom:12px' }, h('div', { class: 't-meta' }, m.role === 'system' ? 'System prompt' : m.role === 'assistant' ? 'The model\'s first reply' : 'You (the app)'), h('pre', { class: 'payload' }, text));
            });
            overlay(h('div', { class: 'modal' },
                h('div', { class: 'card-head' }, h('h2', null, `${which === 'notes' ? 'Tag notes' : row.hybrid ? 'Audit' : 'Tag check'}: ${row.rel}`), h('span', { class: 't-meta' }, `thinking ${data.thinking ? 'on' : 'off'}, ${data.thought ? 'seen' : 'not seen'}`)),
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Everything the model was sent for this one image, then its answer. Nothing from any other image is in it.'),
                said,
                h('h3', null, 'The model\'s answer'), h('pre', { class: 'payload' }, data.reply || '(no answer)'),
                data.reasoning ? h('details', { style: 'margin-top:12px' }, h('summary', null, 'Thinking'), h('pre', { class: 'payload' }, data.reasoning)) : null,
                h('details', { style: 'margin-top:12px' }, h('summary', null, 'The whole request, as sent'), h('pre', { class: 'payload' }, JSON.stringify(data.body, null, 2)))), { center: true });
        });
    }

    // ---- Drawing the tab and keeping it live -------------------------------------------------------------

    let leftSlot = null;
    function renderLeft() {
        if (leftSlot) keepFocus(leftSlot, () => leftSlot.replaceChildren(systemCard(), ...(page.system === 'classic' ? [taggerCard(), checkCard()] : [hybridCard()]), jarsCard()));
    }

    function render() {
        if (needsDataset(panel)) return;
        blocks.clear();
        leftSlot = h('div', null);
        panel.replaceChildren(h('div', { class: 'cols side-left' }, leftSlot, h('div', null, reviewCard())));
        renderLeft();
        drawList(true);
    }

    // After the batch moves on: new data, the counts on the left, and only the images that changed.
    function refreshAll() {
        if (!leftSlot || !leftSlot.isConnected) return;
        const active = document.activeElement;
        if (!(active && leftSlot.contains(active))) renderLeft();
        else refreshLive();
        drawList(false);
        updateFoot();
        if (filterSlot) filterSlot.replaceChildren(filterBar());
    }
    const refreshSoon = debounce(() => act(null, async () => { await load(); refreshAll(); }), 400);

    on('tags_progress', (event) => {
        if (!page) return;
        const was = page.job && page.job.state, before = page.job && page.job.done;
        page.job = event;
        watch();
        if (App.tab !== 'labels') return;
        if (was === 'running' && event.state !== 'running') {
            playGumdrops();
            act(null, async () => { await load(); refreshAll(); });
        } else {
            refreshLive();
            if (event.done !== before) refreshSoon();
        }
    });
    on('tags_text', (event) => {
        if (!page || !page.job || App.tab !== 'labels') return;
        const card = (page.job.in_flight || []).find((c) => c.id === event.id);
        if (!card) return;
        Object.assign(card, event);
        refreshLive();
    });
    on('own_progress', (event) => {
        if (!page || !page.own) return;
        const mine = event.which === 'style' ? page.styles : page.own, other = event.which === 'style' ? page.own : page.styles;
        const was = (mine.job || {}).state, before = (mine.job || {}).done;
        mine.job = event;
        mine.busy = other.busy = event.state === 'running';
        watch();
        if (App.tab !== 'labels') return;
        if (was === 'running' && event.state !== 'running') act(null, async () => { await load(); drawList(false); updateFoot(); });
        else { drawMass(); if (event.done !== before) refreshSoon(); }
    });
    on('hybrid_progress', (event) => {
        if (!page) return;
        const was = (page.hybrid.job || {}).state, before = (page.hybrid.job || {}).done;
        page.hybrid.job = event;
        watch();
        if (App.tab !== 'labels') return;
        if (was === 'running' && event.state !== 'running') {
            playGumdrops();
            act(null, async () => { await load(); renderLeft(); drawList(false); updateFoot(); });
        } else {
            refreshHybrid();
            if (event.done !== before) refreshSoon();
        }
    });
    on('hybrid_text', (event) => {
        if (!page || App.tab !== 'labels') return;
        const card = ((page.hybrid.job || {}).in_flight || []).find((c) => c.id === event.id);
        if (!card) return;
        Object.assign(card, event);
        refreshHybrid();
    });
    on('tag_progress', (event) => {
        if (!page) return;
        const was = (page.tag_job || {}).state;
        page.tag_job = event;
        watch();
        if (App.tab !== 'labels') return;
        if (was === 'running' && event.state !== 'running') act(null, async () => { await load(); renderLeft(); drawList(true); });
        else if (taggerSlot && taggerSlot.isConnected) taggerSlot.replaceChildren(taggerLine());
    });

    App.tabs.labels = {
        show: () => act(null, async () => {
            if (!App.dataset.open) { needsDataset(panel); return; }
            await load();
            render();
        }),
    };
})();
