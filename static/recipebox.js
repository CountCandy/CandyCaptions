// Recipe Box (Prompts): the recipes, one per version of the prompts. A caption recipe holds the system prompt, the
// message sent with each image, the lines that add the tags and the hint, and thinking; it is for one kind of
// dataset (Style, Character, Concept) or any kind, and each kind has a default. A tag-check recipe holds the
// tag check's prompts; Label Maker (Tags) picks which one a dataset uses. The model settings live in Candy Shop
// (Connect). "Test in Taste Test" ticks a caption recipe there, so it can be run against the others.

(function () {
    const panel = $('#panel-recipes');
    let book = { recipes: [], sent: [], thinking_control: null, model_settings: {}, kinds: {}, dataset_kind: null, tag_recipe: null };
    let openId = null;
    let draft = null;          // the open recipe as you are changing it
    let dirty = false;

    const recipe = (id) => book.recipes.find((r) => r.id === id);
    const GROUPS = [
        ['tags', 'Tag check', 'used in Label Maker (Tags)'],
        ['audit', 'Hybrid audit', 'Hybrid B\'s prompt, picked in Label Maker (Tags)'],
        ['owntags', 'Your own tags', 'the mass stage\'s prompt, picked in Label Maker (Tags)'],
        ['styletags', 'Styles', 'the prompt that places style tags, picked in Label Maker (Tags)'],
        ['critic', 'Caption critic', 'Bad Apples\' prompt (the caption check), picked in Taste Test'],
        ['style', 'Style', 'for a style LoRA'],
        ['character', 'Character', 'for a character LoRA'],
        ['concept', 'Concept', 'for a concept LoRA'],
        ['', 'Any kind', 'tested prompts and the bar to beat'],
    ];
    const groupOf = (r) => (r.step === 'tags' ? 'tags' : r.step === 'audit' ? 'audit' : r.step === 'critic' ? 'critic' : r.step === 'owntags' ? 'owntags' : r.step === 'styletags' ? 'styletags' : r.kind || '');
    const kindName = (key) => (GROUPS.find(([k]) => k === key) || [])[1] || 'Any kind';

    async function load() {
        book = await api('/api/recipes');
        if (!recipe(openId)) openId = (book.recipes.find((r) => r.default && groupOf(r) === book.dataset_kind) || book.recipes[0] || {}).id || null;
        if (!dirty || !draft || draft.id !== openId) startDraft();
    }

    function startDraft() {
        const r = recipe(openId);
        draft = r ? JSON.parse(JSON.stringify(r)) : null;
        dirty = false;
    }

    // Leaving a recipe with changes asks first, so nothing typed is lost by a click.
    function leave() {
        if (!dirty) return true;
        return confirm(`Your changes to "${recipe(openId).name}" are not saved. Leave them?`);
    }

    function listItem(r) {
        const marks = [];
        if (r.default) marks.push(chip('ok', 'default'));
        if (r.not_ready) marks.push(chip('warn', 'not ready'));
        else if (r.step === 'caption') marks.push(h('span', { class: 't-meta' }, (r.sheet_system || '').trim() ? `two-step${r.thinking.caption && r.thinking.sheet ? '' : ' · thinking off'}` : r.thinking.caption ? 'thinking on' : 'thinking off'));
        return h('button', {
            class: 'quiet', role: 'listitem', 'aria-current': r.id === openId ? 'true' : null,
            onclick: () => { if (r.id === openId || !leave()) return; openId = r.id; startDraft(); render(); },
        }, h('span', { class: 'recipe-name' }, r.name, r.edited ? h('span', { class: 't-meta' }, ' · edited') : null), h('span', { class: 'recipe-marks' }, marks));
    }

    function listCard() {
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Recipes', h('span', { class: 't-plain' }, 'one per version of the prompts'))),
            GROUPS.map(([key, name, plain]) => {
                const items = book.recipes.filter((r) => groupOf(r) === key);
                if (!items.length) return null;
                const here = key && key === book.dataset_kind ? ' · this dataset' : '';
                return h('div', { class: 'recipe-group' },
                    h('h3', null, name, h('span', { class: 't-plain' }, plain + here)),
                    h('div', { class: 'recipe-list', role: 'list' }, items.map(listItem)));
            }),
            h('p', { class: 't-help', style: 'margin-top:12px' }, 'Every recipe can be changed. Tests already run keep their own copy of the recipe, so an edit never changes an old result. A built-in recipe you have changed shows "edited" in the list and gets a "Reset" button at the bottom right of its card, which puts it back as it came. A recipe of your own gets "Delete" there.'));
    }

    function settingsLine() {
        const ms = book.model_settings || {};
        const names = [['temperature', 'temperature'], ['top_k', 'top k'], ['top_p', 'top p'], ['min_p', 'min p'], ['repeat_penalty', 'repeat penalty'],
            ['max_tokens', 'longest answer'], ['max_tokens_thinking', 'thinking room'], ['long_side', 'image long side']];
        const sampling = ['temperature', 'top_k', 'top_p', 'min_p', 'repeat_penalty'];
        const shown = names.filter(([key]) => ms[key] != null)
            .map(([key, name]) => `${name} ${ms[key]}${sampling.includes(key) && !book.sent.includes(key) ? ' (set in the server)' : ''}`);
        return h('p', { class: 't-help' }, 'Model settings, the same for every recipe: ', shown.join(', '), '. ',
            h('a', { href: '#', onclick: (e) => { e.preventDefault(); showTab('connect'); } }, 'Change them in Candy Shop (Connect)'), '.');
    }

    // The buttons that send a recipe somewhere: Taste Test for a caption recipe, Label Maker for a tag check.
    function useButton(r) {
        if (r.step === 'styletags') {
            return h('button', { class: 'quiet', disabled: !App.dataset.open, title: 'Label Maker\'s mass stage uses this prompt on this dataset when the model places the style tags',
                onclick: (e) => act(e.target, async () => { await api('/api/dataset/settings', 'PUT', { style_recipe: r.id }); toast(`"${r.name}" is the prompt for the style tags on this dataset.`); }) }, 'Use on this dataset');
        }
        if (r.step === 'owntags') {
            return h('button', { class: 'quiet', disabled: !App.dataset.open, title: 'Label Maker\'s mass stage uses this prompt on this dataset when the model places your own tags',
                onclick: (e) => act(e.target, async () => { await api('/api/dataset/settings', 'PUT', { own_recipe: r.id }); toast(`"${r.name}" is the prompt for your own tags on this dataset.`); }) }, 'Use on this dataset');
        }
        if (r.step === 'critic') {
            return h('button', { class: 'quiet', title: 'Bad Apples (the caption check) in Taste Test uses this prompt for its critic',
                onclick: () => { if (!leave()) return; dirty = false; startDraft(); App.tabs.bench.useCritic(r.id); toast(`"${r.name}" is picked for Bad Apples in Taste Test (Test bench).`); } }, 'Use in Taste Test');
        }
        if (r.step === 'audit') {
            const names = { 'hybrid-b': 'Hybrid B' };
            return Object.keys(names).map((system) => {
                const inUse = (book.audit_recipe || {})[system] === r.id;
                return h('button', { class: 'quiet', disabled: inUse || !App.dataset.open,
                    title: !App.dataset.open ? 'Open a folder in Pantry (Images) first' : inUse ? `${names[system]} already uses it on this dataset` : `${names[system]} uses this prompt on this dataset from now on`,
                    onclick: (e) => act(e.target, async () => {
                        if (!leave()) return;
                        dirty = false;
                        startDraft();
                        await api('/api/dataset/settings', 'PUT', { audit_recipe_b: r.id });
                        toast(`${names[system]} in Label Maker (Tags) now uses "${r.name}".`);
                        book = await api('/api/recipes');
                        render();
                    }) }, inUse ? `Used by ${names[system]}` : `Use for ${names[system]}`);
            });
        }
        if (r.step === 'tags') {
            const inUse = book.tag_recipe === r.id;
            return h('button', { class: 'quiet', disabled: inUse || !App.dataset.open,
                title: !App.dataset.open ? 'Open a folder in Pantry (Images) first' : inUse ? 'This dataset\'s tag check already uses it' : 'The tag check of this dataset uses this recipe from now on',
                onclick: (e) => act(e.target, async () => {
                    if (!leave()) return;
                    dirty = false;
                    startDraft();
                    await api('/api/dataset/settings', 'PUT', { tag_recipe: r.id });
                    toast(`The tag check in Label Maker (Tags) now uses "${r.name}".`);
                    showTab('labels');
                }) }, inUse ? 'Used in Label Maker' : 'Use in Label Maker');
        }
        return h('button', { class: 'quiet', disabled: !!r.not_ready, title: r.not_ready || 'Tick this recipe in Taste Test (Test bench), next to the ones already ticked, to compare them',
            onclick: () => { if (!leave()) return; dirty = false; startDraft(); App.tabs.bench.useRecipe(r.id); toast(`"${r.name}" is ticked in Taste Test (Test bench).`); } }, 'Test in Taste Test');
    }

    function defaultButton(r) {
        const key = groupOf(r);
        if (!key || key === 'audit' || key === 'critic' || key === 'owntags' || key === 'styletags') return null;
        const what = key === 'tags' ? 'the default tag check' : `the default for ${kindName(key)}`;
        return h('button', { class: 'quiet', disabled: r.default || dirty,
            title: r.default ? `This is ${what}.` : dirty ? 'Save your changes first.' : `Make this ${what}. ${key === 'tags' ? 'A dataset that has not picked a tag check uses it.' : `Candy Factory (Run) will use it for ${kindName(key)} datasets from build piece 5.`}`,
            onclick: (e) => act(e.target, async () => {
                book = await api(`/api/recipes/${r.id}/default`, 'POST');
                toast(`"${r.name}" is now ${what}.`);
                render();
            }) }, r.default ? 'Default' : 'Make default');
    }

    function editorCard() {
        const r = recipe(openId);
        if (!r || !draft) return h('div', { class: 'card' }, h('p', { class: 't-help' }, 'No recipes.'));
        const critic = r.step === 'critic', own = r.step === 'owntags' || r.step === 'styletags';
        const audit = r.step === 'audit' || critic || own;
        const tags = r.step === 'tags' || audit;
        let saveButton = null;
        const changed = () => { dirty = true; if (saveButton) saveButton.disabled = false; };
        const box = (key, rows, attrs = {}) => h('textarea', { rows, value: draft[key] || '', ...attrs,
            oninput: (e) => { draft[key] = e.target.value; changed(); } });
        saveButton = h('button', { disabled: !dirty, onclick: (e) => act(e.target, async () => {
            book = await api(`/api/recipes/${r.id}`, 'PUT', draft);
            dirty = false;
            startDraft();
            toast(`Saved "${recipe(openId).name}".`);
            render();
        }) }, 'Save recipe');
        const who = r.builtin ? (r.edited ? 'built in, edited' : 'built in') : 'yours';
        const twoStep = () => !!(draft.sheet_system || '').trim();
        const kindSelect = h('select', { onchange: (e) => { draft.kind = e.target.value; changed(); } },
            GROUPS.filter(([key]) => key !== 'tags' && key !== 'audit' && key !== 'critic' && key !== 'owntags' && key !== 'styletags').map(([key, name]) => h('option', { value: key, selected: (draft.kind || '') === key }, name)));
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, r.name, h('span', { class: 't-plain' }, `${r.step === 'styletags' ? 'styles' : own ? 'your own tags' : critic ? 'caption critic' : audit ? 'hybrid audit' : tags ? 'tag check' : 'caption'}, ${who}`))),
            h('p', { class: 't-help' }, r.about || 'Your own recipe.'),
            r.not_ready ? notice('warn', 'Not ready to test yet.', r.not_ready) : null,
            h('div', { class: 'fields' },
                r.builtin ? null : field('Name', h('input', { type: 'text', value: draft.name, oninput: (e) => { draft.name = e.target.value; changed(); } })),
                tags ? null : field('Kind of dataset', kindSelect, { help: 'Which group it is listed in, and which default it can be.' })),
            tags ? null : h('div', { class: 'well', style: 'margin-bottom:16px' },
                h('h3', null, 'Step 1: the fact sheet', h('span', { class: 't-plain' }, 'only for a two-step recipe; leave the prompt empty for one request')),
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, twoStep() ? 'This recipe sends two requests for each image. Step 1: the model sees the image, the dataset hint and the image\'s hint, never the tags, and fills in a fact sheet. Step 2: it gets the image again (first, unless you switch that off below), then the fact sheet, the tags and the hints, and writes the caption with the system prompt below.'
                    : 'This recipe sends one request: the image with the tags and hints. Write a fact sheet prompt here to make it two-step.'),
                field('Fact sheet prompt', box('sheet_system', twoStep() ? 14 : 3, { class: 'recipe-system', onchange: () => render() }), { plain: 'step 1\'s standing instructions' }),
                twoStep() ? h('div', { class: 'fields' },
                    field('Step 1 request', box('sheet_request', 2), { plain: 'the message sent with the image', help: 'The dataset hint line and the hint line below are added after it. The tags line is not.' }),
                    field('Fact sheet line', box('sheet_line', 2), { plain: 'in step 2', help: 'How step 2 is given the fact sheet; {sheet} is the fact sheet.' })) : null,
                twoStep() ? choice('checkbox', 'Thinking on for the fact sheet', { checked: !!draft.thinking.sheet,
                    onchange: (e) => { draft.thinking.sheet = e.target.checked; changed(); } }) : null,
                twoStep() ? choice('checkbox', 'Step 2 sees the image too', { checked: draft.step2_image !== false,
                    help: 'On: the image is sent again in step 2, before the fact sheet, so the model can check the fact sheet and the tags against it. Off: step 2 writes from the text alone. To compare the two in Taste Test, duplicate the recipe and switch this off in the copy.',
                    onchange: (e) => { draft.step2_image = e.target.checked; changed(); render(); } }) : null),
            field(tags ? 'System prompt' : twoStep() ? 'Caption prompt (step 2)' : 'System prompt', box('system', 18, { class: 'recipe-system' }), {
                plain: r.id === 'old-baseline' ? 'paste your prompt writer here; it is kept on this computer only' : twoStep() && !tags ? draft.step2_image === false ? 'the standing instructions for writing the caption; the model has the fact sheet, not the image' : 'the standing instructions for writing the caption; the model has the image and the fact sheet' : 'the standing instructions for the model',
                help: own ? 'The mass stage reads JSON with "present" and "absent", so the prompt has to ask for those. The tags of the list and their meanings are added after it by the app.'
                    : critic ? 'Bad Apples reads JSON with "ok" and "issues" (each with "category", "severity", "quote" and "problem"), so the prompt has to ask for those. The caption, and for method A + B the tags, are added after it by the app.'
                    : audit ? 'Label Maker reads JSON with "remove", "conflicts", "viewpoint", "framing" and "gaze", so the prompt has to ask for those. The candidate tags, the pick-one groups and the three menus are added after it by the app.'
                    : tags ? 'Label Maker reads the four lines KEEP, REMOVE, ADD and UNSURE, so the prompt has to ask for them.' : null }),
            audit ? null : field('Request', box('request', tags ? 2 : 3), { plain: twoStep() && !tags ? 'the message step 2 starts with' : 'the message sent with the image',
                help: tags ? 'Optional. Sent before the tags. Prompt C sends none.' : null }),
            h('div', { class: 'fields' },
                audit ? null : field('Tags line', box('tags_line', 2), { help: tags ? '{tags} is the list. The trigger word is never in it.' : 'Added when the image has tags; {tags} is the list, without the trigger word. Empty sends no tags.' }),
                field('Dataset hint line', box('facts_line', 2), { help: 'Added when the dataset has a dataset hint; {facts} is the hint. Empty sends none, to test without it.' }),
                field('Hint line', box('note_line', 2), { help: tags ? 'Added when the image has a hint; {note} is the hint.' : 'Added when hints are on and the image has one; {note} is the hint.' })),
            tags
                ? h('p', { class: 't-help' }, own ? 'It uses the tag check\'s thinking switch and the audit\'s temperature, thinking room and votes, all set in Label Maker (Tags). To compare two wordings, duplicate this prompt, change the copy, and run both in Taste Test under "Your own tags".'
                    : critic ? 'Thinking for the critic is switched in Taste Test (Test bench), under "Caption check". To compare two wordings, duplicate this prompt, change the copy, and run each on the same captions.'
                    : audit ? 'Thinking for the audit is switched in Label Maker (Tags). To compare two wordings, duplicate this prompt, change the copy, and add both in Taste Test (Test bench), "Tagging systems".'
                    : 'Thinking for the tag check and for tag notes is switched in Label Maker (Tags).')
                : choice('checkbox', 'Thinking on for the caption', { checked: !!draft.thinking.caption,
                    help: 'Slower; it settles conflicts between a tag and a hint.',
                    onchange: (e) => { draft.thinking.caption = e.target.checked; changed(); } }),
            !tags && !book.thinking_control ? notice('warn', 'The app cannot switch thinking for each request on this server yet.',
                'Click "Test connection" in Candy Shop (Connect) with the model loaded. Until then the model thinks or not as the server is set.') : null,
            settingsLine(),
            h('div', { class: 'card-foot' },
                saveButton,
                useButton(r),
                defaultButton(r),
                h('button', { class: 'quiet', title: 'Make a copy you can change. Each version keeps its own results.', onclick: (e) => act(e.target, async () => {
                    if (!leave()) return;
                    const name = prompt('Name the copy, such as "v3: shorter style rule"', `${r.name} (copy)`);
                    if (name === null) return;
                    const made = await api(`/api/recipes/${r.id}/duplicate`, 'POST', { name });
                    book = made;
                    openId = made.id;
                    startDraft();
                    render();
                }) }, 'Duplicate'),
                r.builtin && !r.edited ? h('span', { class: 'push t-meta', title: 'A "Reset" button shows here once you change and save this built-in recipe' }, 'As it came: nothing to reset')
                    : h('span', { class: 'push' }, h('button', { class: 'danger', onclick: (e) => act(e.target, async () => {
                    if (!confirm(r.builtin ? `Put "${r.name}" back as it came? Your changes to it are removed${r.id === 'old-baseline' ? ', and so is your pasted prompt writer' : ''}.` : `Delete "${r.name}"? Tests already run with it keep their own copy.`)) return;
                    book = await api(`/api/recipes/${r.id}`, 'DELETE');
                    openId = r.builtin ? r.id : (book.recipes[0] || {}).id;
                    startDraft();
                    render();
                }) }, r.builtin ? 'Reset' : 'Delete'))));
    }

    // The Leave-Out Jars, one fold-out section each: the tags each keeps out of the tag files and the words it keeps
    // out of the captions, in boxes you can add to. Label Maker (Tags) ticks them for each dataset.
    let jars = [];
    function jarsCard() {
        const list = (items) => (items || []).join(', ');
        return h('div', { class: 'card', style: 'margin-top:24px' },
            h('div', { class: 'card-head' }, h('h2', null, 'Leave-Out Jars', h('span', { class: 't-plain' }, 'what each leave-out preset cuts'))),
            h('p', { class: 't-help' }, 'Tick the jars for each dataset in Label Maker (Tags). Changes here reach the tag files the next time the tagger writes them, or when you click "Apply the jars and lists to the tag files" there. The code checks in Taste Test flag the caption words.'),
            jars.map((jar) => {
                const draft = { tags: list(jar.tags), phrases: list(jar.phrases) };
                let save = null;
                const changed = () => { if (save) save.disabled = false; };
                const box = (key, rows, attrs = {}) => h('textarea', { rows, value: draft[key], ...attrs, oninput: (e) => { draft[key] = e.target.value; changed(); } });
                save = h('button', { disabled: true, onclick: (e) => act(e.target, async () => {
                    const data = await api(`/api/wordlists/jars/${jar.id}`, 'PUT', draft);
                    jars = data.jars;
                    App.wordlists = data.wordlists;
                    toast(`Saved the "${jar.name}" jar.`);
                    render(jar.id);
                }) }, 'Save this jar');
                return h('details', { class: 'jar-edit', 'data-jar': jar.id, keep: `recipes-jar-${jar.id}` },
                    h('summary', null, h('b', null, jar.name), h('span', { class: 't-meta' }, ` · ${(jar.tags || []).length} tags, ${(jar.phrases || []).length} caption words · ticked at first for ${jar.starts}`),
                        jar.changed ? h('span', null, ' ', chip('info', 'edited')) : null),
                    h('p', { class: 't-help' }, jar.why),
                    field('Tags it keeps out of the tag files', box('tags', 5, { spellcheck: 'false' }), { plain: 'commas or one per line',
                        help: '* stands for anything: "* username" takes out every tag ending in username.' }),
                    (jar.group_tags || []).length ? h('p', { class: 't-help' }, h('b', null, `It also takes out the "${jar.tag_groups.join('", "')}" tag group: `), list(jar.group_tags),
                        '. That group is in the word lists below, under tag_groups.') : null,
                    field('Words it keeps out of the captions', box('phrases', 3), { plain: 'commas or one per line',
                        help: 'The code checks flag these in a caption. They never change one.' }),
                    h('div', { class: 'card-foot' }, save,
                        jar.builtin && jar.changed ? h('button', { class: 'quiet', onclick: (e) => act(e.target, async () => {
                            if (!confirm(`Put the "${jar.name}" jar back as it came? Your changes to it are removed.`)) return;
                            const data = await api(`/api/wordlists/jars/${jar.id}`, 'PUT', { reset: true });
                            jars = data.jars;
                            App.wordlists = data.wordlists;
                            render(jar.id);
                        }) }, 'Reset') : null));
            }));
    }

    // Quick picks for hints (owner, 17 December): the buttons under Pantry's hint boxes. The categories and their
    // tags, each tag's description, and your own example image for it, which the popup shows on hover. The app
    // ships no images of its own. Category and description changes wait for "Save quick picks"; an image is kept
    // the moment it is chosen.
    let picks = null, picksDraft = null, picksDirty = false, picksSlot = null;
    const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
    const pickKey = (tag) => String(tag).toLowerCase().replace(/_/g, ' ').replace(/\s+/g, ' ').trim();
    const pickList = (text) => {
        const out = [];
        for (const part of String(text).split(',')) {
            const tag = part.replace(/_/g, ' ').replace(/\s+/g, ' ').trim();
            if (tag && !out.some((t) => pickKey(t) === pickKey(tag))) out.push(tag);
        }
        return out;
    };
    function takePicks(data) {
        picks = data;
        picksDraft = { categories: JSON.parse(JSON.stringify(data.categories)), notes: { ...data.notes } };
        picksDirty = false;
    }
    // A chosen file, made small in the browser before it is sent: no side over 640 pixels.
    async function smallPicture(file) {
        const bitmap = await createImageBitmap(file);
        const scale = Math.min(1, 640 / Math.max(bitmap.width, bitmap.height));
        const canvas = h('canvas', { width: Math.max(1, Math.round(bitmap.width * scale)), height: Math.max(1, Math.round(bitmap.height * scale)) });
        const pen = canvas.getContext('2d');
        pen.fillStyle = '#fff';
        pen.fillRect(0, 0, canvas.width, canvas.height);
        pen.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        return canvas.toDataURL('image/jpeg', 0.9);
    }
    function drawPicks() {
        if (!picksSlot || !picksDraft) return;
        const cats = picksDraft.categories;
        const touched = () => { picksDirty = true; const s = picksSlot.querySelector('.picks-state'); if (s) s.textContent = 'Changes not saved yet.'; };
        const move = (i, by) => { const [c] = cats.splice(i, 1); cats.splice(i + by, 0, c); touched(); keepFocus(picksSlot, drawPicks); };
        const setImage = (tag, data) => act(null, async () => {
            picks = await api('/api/hintpicks/image', 'PUT', { tag, data });
            await loadHintPicks(true);
            keepFocus(picksSlot, drawPicks);
            toast(data ? `Example image for "${tag}" saved.` : `Example image for "${tag}" removed.`);
        });
        const noteRow = (tag) => {
            const image = picks.images[pickKey(tag)];
            const file = h('input', { type: 'file', accept: 'image/*', hidden: true, onchange: (e) => act(null, async () => {
                const chosen = e.target.files[0];
                if (!chosen) return;
                let data;
                try { data = await smallPicture(chosen); } catch (err) { throw new Error('That file could not be read as an image.'); }
                await setImage(tag, data);
            }) });
            return h('div', { class: 'picks-note' },
                h('b', null, tag),
                h('textarea', { rows: 2, spellcheck: 'true', value: picksDraft.notes[pickKey(tag)] || '', placeholder: 'What this tag means, in a sentence', 'aria-label': `Description of ${tag}`,
                    'data-focus': `pick-note-${pickKey(tag)}`, oninput: (e) => { picksDraft.notes[pickKey(tag)] = e.target.value; touched(); } }),
                h('div', { class: 'row' }, image ? h('img', { src: image, alt: `Example of ${tag}` }) : null, file,
                    h('button', { class: 'quiet small', onclick: () => file.click() }, image ? 'Change image' : 'Add an image'),
                    image ? h('button', { class: 'ghost small', onclick: () => setImage(tag, '') }, 'Remove') : null));
        };
        const block = (c, i) => h('div', { class: 'picks-cat' },
            h('div', { class: 'picks-head' },
                h('input', { type: 'text', value: c.name, placeholder: 'Category name', spellcheck: 'true', 'aria-label': 'Category name', 'data-focus': `pick-name-${i}`, oninput: (e) => { c.name = e.target.value; touched(); } }),
                h('button', { class: 'ghost small', disabled: i === 0, title: 'Move this category up', onclick: () => move(i, -1) }, 'Up'),
                h('button', { class: 'ghost small', disabled: i === cats.length - 1, title: 'Move this category down', onclick: () => move(i, 1) }, 'Down'),
                h('button', { class: 'ghost small', onclick: () => {
                    if (!confirm(`Delete the category "${c.name || 'without a name'}" and its ${plural(c.tags.length, 'tag')}? Descriptions and images are kept in case you add a tag back.`)) return;
                    cats.splice(i, 1); touched(); keepFocus(picksSlot, drawPicks);
                } }, 'Delete category')),
            field('Tags', h('textarea', { rows: 2, spellcheck: 'true', value: c.tags.join(', '), 'aria-label': `Tags in ${c.name}`, 'data-focus': `pick-tags-${i}`,
                onchange: (e) => { c.tags = pickList(e.target.value); touched(); keepFocus(picksSlot, drawPicks); } }),
                { plain: 'with commas between them, in the order the buttons show' }),
            field('How many at once', h('select', { 'aria-label': `How many picks at once in ${c.name}`, onchange: (e) => { c.one = e.target.value; touched(); keepFocus(picksSlot, drawPicks); } },
                [['', 'Any number at once'], ['all', 'Only one in this row'], ['some', 'Only one among some of them']].map(([value, name]) => h('option', { value, selected: c.one === value }, name))),
                { help: 'Where only one fits an image, such as a shot size, picking another replaces the first.' }),
            c.one === 'some' ? field('Only one of these', h('input', { type: 'text', value: (c.group || []).join(', '), spellcheck: 'true', 'data-focus': `pick-group-${i}`,
                onchange: (e) => { c.group = pickList(e.target.value); touched(); } }), { plain: 'tags from this row, with commas' }) : null,
            h('details', { keep: `recipes-picks-notes-${i}` }, h('summary', null, 'Descriptions and example images', h('span', { class: 't-plain' }, `${plural(c.tags.length, 'tag')}, ${c.tags.filter((t) => picks.images[pickKey(t)]).length} with an image`)),
                c.tags.length ? c.tags.map(noteRow) : h('p', { class: 't-meta' }, 'Add tags above first.')));
        picksSlot.replaceChildren(
            h('p', { class: 't-help', style: 'margin:12px 0 0' }, 'These are the buttons under each hint box in Pantry (Dataset). Hovering over a button for a second shows its description and example image. ',
                'The app comes with a description for each of its own tags and with no images: the pictures on Danbooru belong to their artists, so add your own examples here. They stay on this computer, in the app\'s data folder.'),
            cats.map(block),
            h('div', { class: 'card-foot' },
                h('button', { onclick: (e) => act(e.target, async () => {
                    takePicks(await api('/api/hintpicks', 'PUT', picksDraft));
                    await loadHintPicks(true);
                    drawPicks();
                    toast('Quick picks saved.');
                }) }, 'Save quick picks'),
                h('button', { class: 'quiet', onclick: () => { cats.push({ name: '', tags: [], one: '', group: [] }); touched(); keepFocus(picksSlot, drawPicks); } }, 'Add a category'),
                picks.changed ? h('button', { class: 'quiet', onclick: (e) => act(e.target, async () => {
                    if (!confirm('Put the quick picks back as they came? Your categories and descriptions are replaced. Your example images are kept.')) return;
                    takePicks(await api('/api/hintpicks', 'PUT', { reset: true }));
                    await loadHintPicks(true);
                    drawPicks();
                    toast('Quick picks put back as they came.');
                }) }, 'Put the starting list back') : null,
                h('span', { class: 't-meta picks-state' }, picksDirty ? 'Changes not saved yet.' : '')));
    }
    function picksCard() {
        picksSlot = h('div', null);
        drawPicks();
        return h('details', { class: 'card', style: 'margin-top:24px', keep: 'recipes-hint-picks' },
            h('summary', null, 'Quick picks for hints: the buttons under a hint box, their descriptions and example images'), picksSlot);
    }

    // The word lists: the Leave-Out Jars and the tag groups a jar can take in. Kept here, below the recipes, as one block of JSON.
    function wordlistCard() {
        const area = h('textarea', { class: 'mono', rows: 16, spellcheck: 'false', 'aria-label': 'Word lists, as JSON' }, JSON.stringify(App.wordlists, null, 2));
        return h('details', { class: 'card', style: 'margin-top:24px', keep: 'recipes-word-lists' },
            h('summary', null, 'Word lists: the Leave-Out Jars and their tag groups'),
            h('p', { class: 't-help', style: 'margin:12px 0 8px' },
                '"leave_out" holds each Leave-Out Jar, edited above. "tag_groups" holds the tag groups a jar can take in by name, such as "style".'),
            area,
            h('div', { class: 'card-foot' },
                h('button', { onclick: (e) => act(e.target, async () => {
                    let parsed;
                    try { parsed = JSON.parse(area.value); } catch (err) { throw new Error(`That is not valid JSON: ${err.message}`); }
                    App.wordlists = (await api('/api/wordlists', 'PUT', { wordlists: parsed })).wordlists;
                    jars = (await api('/api/wordlists/jars')).jars;
                    toast('Word lists saved.');
                    render();
                }) }, 'Save word lists'),
                h('button', { class: 'quiet', onclick: (e) => act(e.target, async () => {
                    if (!confirm('Put the word lists back as they came? Your changes to them are removed.')) return;
                    App.wordlists = (await api('/api/wordlists', 'PUT', { reset: true })).wordlists;
                    jars = (await api('/api/wordlists/jars')).jars;
                    render();
                    toast('Word lists put back as they came.');
                }) }, 'Reset')));
    }

    // `openJar` keeps that jar's section open after a save, so you stay where you were.
    function render(openJar = null) {
        const open = new Set([...panel.querySelectorAll('details.jar-edit[open]')].map((d) => d.dataset.jar));
        if (openJar) open.add(openJar);
        panel.replaceChildren(h('div', { class: 'cols side-left' }, h('div', null, listCard()), h('div', null, editorCard())), picksCard(), jarsCard(), wordlistCard());
        panel.querySelectorAll('details.jar-edit').forEach((d) => { if (open.has(d.dataset.jar)) d.open = true; });
    }

    App.tabs.recipes = {
        show: () => act(null, async () => {
            await Promise.all([load(), App.wordlists ? null : App.loadWordlists(), api('/api/wordlists/jars').then((d) => { jars = d.jars; }),
                picksDirty ? null : api('/api/hintpicks').then(takePicks)]);
            render();
        }),
        // Open one recipe, such as the tag check Label Maker (Tags) uses.
        open: (id) => { if (dirty && id !== openId && !leave()) return; openId = id; dirty = false; draft = null; showTab('recipes'); },
    };
})();
