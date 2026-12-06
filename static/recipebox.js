// Recipe Box (Prompts): the recipes, one per version of the prompts. A recipe holds the system prompt, the
// message sent with each image, the lines that add the tags and the hint, and thinking. The model settings
// live in Candy Shop (Connect). "Test in Taste Test" ticks a recipe there, so it can be run against the others.
// Until build piece 6, the old field prefills are here too, behind the "Old prefills" switch.

(function () {
    const panel = $('#panel-recipes');
    let view = localStorage.getItem('recipeBoxView') === 'old' ? 'old' : 'prompts';
    let book = { recipes: [], sent: [], thinking_control: null, model_settings: {} };
    let openId = null;
    let draft = null;          // the open recipe as you are changing it
    let dirty = false;

    const recipe = (id) => book.recipes.find((r) => r.id === id);

    async function load() {
        book = await api('/api/recipes');
        if (!recipe(openId)) openId = book.recipes[0] ? book.recipes[0].id : null;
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

    function listCard() {
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Recipes', h('span', { class: 't-plain' }, 'one per version of the prompts'))),
            h('div', { class: 'recipe-list', role: 'list' }, book.recipes.map((r) => h('button', {
                class: 'quiet', role: 'listitem', 'aria-current': r.id === openId ? 'true' : null,
                onclick: () => { if (r.id === openId || !leave()) return; openId = r.id; startDraft(); render(); },
            }, h('span', { class: 'recipe-name' }, r.locked ? '🔒 ' : '', r.name),
                r.not_ready ? chip('warn', 'not ready') : h('span', { class: 't-meta' }, r.thinking.caption ? 'thinking on' : 'thinking off')))),
            h('p', { class: 't-help', style: 'margin-top:12px' }, 'A locked recipe keeps its results comparable: duplicate it to try a change.'));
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

    function editorCard() {
        const r = recipe(openId);
        if (!r || !draft) return h('div', { class: 'card' }, h('p', { class: 't-help' }, 'No recipes.'));
        const locked = r.locked;
        let saveButton = null;
        const changed = () => { dirty = true; if (saveButton) saveButton.disabled = false; };
        const box = (key, rows, attrs = {}) => h('textarea', { rows, value: draft[key] || '', readonly: locked, ...attrs,
            oninput: (e) => { draft[key] = e.target.value; changed(); } });
        saveButton = locked ? null : h('button', { disabled: !dirty, onclick: (e) => act(e.target, async () => {
            book = await api(`/api/recipes/${r.id}`, 'PUT', draft);
            dirty = false;
            startDraft();
            toast(`Saved "${recipe(openId).name}".`);
            render();
        }) }, 'Save recipe');
        const kind = r.locked ? 'built in, locked' : r.builtin ? 'built in' : 'yours';
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, r.name, h('span', { class: 't-plain' }, kind))),
            h('p', { class: 't-help' }, r.about || 'Your own recipe.'),
            r.not_ready ? notice('warn', 'Not ready to test yet.', r.not_ready) : null,
            r.builtin ? null : field('Name', h('input', { type: 'text', value: draft.name, oninput: (e) => { draft.name = e.target.value; changed(); } })),
            field('System prompt', box('system', 18, { class: 'recipe-system' }), {
                plain: r.id === 'old-baseline' ? 'paste your prompt writer here; it is kept on this computer only' : 'the standing instructions for the model',
                help: locked ? 'Read-only: you can read and copy it, and duplicate the recipe to change it.' : null }),
            field('Request', box('request', 3), { plain: 'the message sent with the image' }),
            h('div', { class: 'fields' },
                field('Tags line', box('tags_line', 2), { help: 'Added when the image has tags; {tags} is the list. Empty sends no tags.' }),
                field('Hint line', box('note_line', 2), { help: 'Added when hints are on and the image has one; {note} is the hint.' })),
            choice('checkbox', 'Thinking on for the caption', { checked: !!draft.thinking.caption, disabled: locked,
                help: 'Slower; it settles conflicts between a tag and a hint.',
                onchange: (e) => { draft.thinking.caption = e.target.checked; changed(); } }),
            book.thinking_control ? null : notice('warn', 'The app cannot switch thinking for each request on this server yet.',
                'Click "Test connection" in Candy Shop (Connect) with the model loaded. Until then the model thinks or not as the server is set.'),
            settingsLine(),
            h('div', { class: 'card-foot' },
                saveButton,
                h('button', { class: 'quiet', disabled: !!r.not_ready, title: r.not_ready || 'Tick this recipe in Taste Test (Test bench), next to the ones already ticked, to compare them',
                    onclick: () => { if (!leave()) return; dirty = false; startDraft(); App.tabs.bench.useRecipe(r.id); toast(`"${r.name}" is ticked in Taste Test (Test bench).`); } }, 'Test in Taste Test'),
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
                locked ? null : h('span', { class: 'push' }, h('button', { class: 'danger', onclick: (e) => act(e.target, async () => {
                    if (!confirm(r.builtin ? `Put "${r.name}" back as it came? Your pasted text is removed.` : `Delete "${r.name}"? Tests already run with it keep their own copy.`)) return;
                    book = await api(`/api/recipes/${r.id}`, 'DELETE');
                    openId = r.builtin ? r.id : (book.recipes[0] || {}).id;
                    startDraft();
                    render();
                }) }, r.builtin ? 'Reset' : 'Delete'))));
    }

    function switcher() {
        return h('div', { style: 'margin-bottom:24px' }, segmented([['prompts', 'Prompts'], ['old', 'Old prefills (old Candy Factory)']], view, (value) => {
            if (value === view) return;
            if (view === 'prompts' && !leave()) { render(); return; }
            view = value;
            localStorage.setItem('recipeBoxView', value);
            App.tabs.recipes.show();
        }, { label: 'What to show' }));
    }

    function render() {
        if (view === 'old') {
            panel.replaceChildren(switcher(), App.tabs.prefillsOld.host);
            return;
        }
        panel.replaceChildren(switcher(), h('div', { class: 'cols side-left' }, h('div', null, listCard()), h('div', null, editorCard())));
    }

    App.tabs.recipes = {
        show: () => act(null, async () => {
            if (view === 'old') { render(); await App.tabs.prefillsOld.show(); return; }
            await load();
            render();
        }),
        // From the old Candy Factory (Run): its recipe link opens the old prefills here.
        openOld: () => { view = 'old'; localStorage.setItem('recipeBoxView', 'old'); showTab('recipes'); },
    };
})();
