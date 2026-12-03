// This dataset's recipe: prefill, trigger word, extra instructions and sampling controls.
// Shown on both the Taste Test and Candy Factory tabs; both edit the same saved settings.

const SLIDERS = [
    // key, label, min, max, step, backend setting it depends on, note
    ['temperature', 'Temperature', 0, 1.5, 0.05, 'temperature', 'Higher values vary wording but risk invented details'],
    ['top_p', 'Top P', 0, 1, 0.01, 'top_p', ''],
    ['top_k', 'Top K', 0, 100, 1, 'top_k', '0 turns it off'],
    ['min_p', 'Min P', 0, 0.3, 0.01, 'min_p', ''],
    ['repeat_penalty', 'Repeat penalty', 1, 1.3, 0.01, 'repeat_penalty', ''],
    ['max_tokens_fields', 'Max tokens, fields', 400, 4000, 50, 'max_tokens', 'Sixteen fields of full sentences run to about 1,000 tokens. Raised by itself when the recipe has many fields.'],
    ['max_tokens_compose', 'Max tokens, caption', 100, 1200, 10, 'max_tokens', 'A 150-word caption is about 210 tokens. Raised by itself to fit the recipe\'s longest caption.'],
    ['long_side', 'Image long side (px)', 768, 2048, 64, null, 'Smaller is faster; larger catches small details'],
];

let saveTimer = null;

// Send any pending edits now. Called before a test or a run starts.
async function flushDatasetSettings() {
    clearTimeout(saveTimer);
    saveTimer = null;
    if (App.dataset.open) await api('/api/dataset/settings', 'PUT', App.dataset.settings);
}

function patchDataset(patch) {
    const settings = App.dataset.settings;
    for (const [key, value] of Object.entries(patch)) {
        if (key === 'sampling') Object.assign(settings.sampling, value); else settings[key] = value;
    }
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => flushDatasetSettings().catch((err) => toast(err.message, true)), 350);
}

function renderRecipe(container) {
    const settings = App.dataset.settings;
    const profile = App.backends[App.settings.backend] || { sampling: [] };
    const prefill = App.prefills.find((p) => p.id === settings.prefill_id) || App.prefills[0];
    const rerender = () => renderRecipe(container);
    const honored = (name) => !name || profile.sampling.includes(name);

    const slider = ([key, label, min, max, step, needs, note]) => {
        const off = !honored(needs);
        const number = h('input', { type: 'number', min, max, step, value: settings.sampling[key], disabled: off });
        const range = h('input', { type: 'range', min, max, step, value: settings.sampling[key], disabled: off });
        const set = (value) => {
            range.value = number.value = value;
            patchDataset({ sampling: { [key]: Number(value) }, preset: ['long_side', 'max_tokens_fields', 'max_tokens_compose'].includes(key) ? settings.preset : 'Custom' });
            const select = $('.preset-select', container);
            if (select) select.value = settings.preset;
        };
        range.oninput = () => set(range.value);
        number.onchange = () => set(number.value);
        return h('div', { class: 'slider-row' + (off ? ' grayed' : ''), title: off ? `${profile.name} ignores this setting, so it is not sent` : note },
            h('span', null, label), range, number);
    };

    const onToggles = prefill.toggles.filter((t) => t.on).map((t) => t.label);
    const custom = settings.preset === 'Custom';
    const presetNames = App.presets.map((p) => p.name);

    container.replaceChildren(
        h('div', { class: 'grid2' },
            h('div', null,
                h('div', { class: 'grid2' },
                    h('div', { class: 'field' }, h('label', null, candy('Recipe', 'prefill')),
                        h('select', {
                            onchange: (e) => {
                                const chosen = App.prefills.find((p) => p.id === e.target.value);
                                const preset = App.presets.find((p) => p.name === chosen.preset);
                                patchDataset({ prefill_id: chosen.id, ...(preset ? { preset: preset.name, sampling: preset.sampling } : {}) });
                                rerender();
                            },
                        }, App.prefills.map((p) => h('option', { value: p.id, selected: p.id === prefill.id }, p.name)))),
                    h('div', { class: 'field' }, h('label', { title: 'The made-up word that stands for what the LoRA teaches. The Label Maker puts it first in every tag file. In a recipe it fills {trigger}: the Character and Concept recipes use it to name the subject; the Style recipe does not write it into captions, which is what the caption opening below is for.' }, 'Trigger word', h('span', { class: 'plain' }, 'leads the tag files; fills {trigger}')),
                        h('input', { type: 'text', value: settings.trigger, placeholder: prefill.id === 'style' ? 'for example KountKandy' : 'names the character or concept', oninput: (e) => patchDataset({ trigger: e.target.value }) }))),
                h('p', { class: 'hint', style: 'margin:-4px 0 10px' }, prefill.summary),
                openingBox(settings, rerender),
                h('div', { class: 'field' }, h('label', null, 'Extra instructions for this dataset', h('span', { class: 'plain' }, 'one per line')),
                    h('textarea', { rows: 7, value: settings.extra_instructions, placeholder: 'The character\'s trigger is kyarine.', oninput: (e) => patchDataset({ extra_instructions: e.target.value }) })),
                h('div', { class: 'field' }, h('label', { title: 'In one pass: the model looks at the image and writes the whole description itself, in one request. The Taste Tester then checks it sentence by sentence. Faster, and the descriptions read more naturally.\nFrom a form: the model first fills in the recipe\'s fields as short notes, the Taste Tester checks every note, and a second request turns the notes into a paragraph. Slower and more cautious.\nBoth are held to the same rules and code checks. After you change this, caption the images again: descriptions made one way cannot be recomposed the other way.' },
                    candy('Mixing Method', 'how the description is written')),
                    h('select', { onchange: (e) => patchDataset({ method: e.target.value }) },
                        [['direct', 'In one pass: the model writes the description while it looks'], ['form', 'From a form: notes first, then a paragraph']].map(([value, label]) => h('option', { value, selected: (settings.method || 'form') === value }, label)))),
                h('div', { class: 'field' }, h('label', { title: 'Told to the model as fact with every image of this dataset, before each image\'s own hint. Use it for who and what turns up in the set, so the model does not have to guess.' },
                    'Known facts about this whole dataset', h('span', { class: 'plain' }, 'told to the model with every image')),
                    h('textarea', { rows: 3, value: settings.knowledge || '', placeholder: 'These are drawings of video game characters. The green owl is a mascot. The girl with the star wand is Rosalina.', oninput: (e) => patchDataset({ knowledge: e.target.value }) })),
                h('p', { class: 'hint' }, 'Options switched on: ', onToggles.length ? onToggles.join(' · ') : 'none', '. ',
                    h('a', { href: '#', onclick: (e) => { e.preventDefault(); showTab('prefills'); } }, 'Edit in the Recipe Box'))),
            h('div', null,
                h('div', { class: 'row', style: 'margin-bottom:10px' },
                    h('label', { style: 'margin:0' }, 'Sampling preset'),
                    h('select', {
                        class: 'preset-select', style: 'width:auto; flex:1', onchange: (e) => {
                            const preset = App.presets.find((p) => p.name === e.target.value);
                            if (preset) patchDataset({ preset: preset.name, sampling: preset.sampling });
                            rerender();
                        },
                    }, [...presetNames, ...(custom ? ['Custom'] : [])].map((name) => h('option', { value: name, selected: name === settings.preset }, name))),
                    h('button', {
                        class: 'quiet small', title: 'Save these sampling values as your own preset', onclick: (e) => act(e.target, async () => {
                            const name = prompt('Name for this preset:');
                            if (!name) return;
                            const s = settings.sampling;
                            const sampling = { temperature: s.temperature, top_p: s.top_p, top_k: s.top_k, min_p: s.min_p, repeat_penalty: s.repeat_penalty };
                            const presets = [...App.presets.filter((p) => !p.builtin && p.name !== name), { name, sampling }];
                            App.presets = (await api('/api/presets', 'PUT', { presets })).presets;
                            patchDataset({ preset: name });
                            rerender();
                        }),
                    }, 'Save as preset')),
                SLIDERS.map(slider),
                h('div', { class: 'slider-row' }, h('span', null, 'Seed'),
                    h('span', { class: 'hint' }, 'fixed, so test runs can be compared'),
                    h('input', { type: 'number', value: settings.sampling.seed, disabled: !honored('seed'), onchange: (e) => patchDataset({ sampling: { seed: Number(e.target.value) || 0 } }) })),
                thinkingRows(settings, patchDataset, rerender))));
}

// The caption opening: words the code puts at the start of every description. The model never writes them,
// so they come out identical on every image, which is what a trigger needs.
let openingIdea = null;
function openingBox(settings, rerender) {
    const d = App.dataset;
    const preview = h('span', null, d.opening ? `Every description starts with: ${d.opening}` : 'Empty: descriptions start with what the model wrote.');
    const save = async (value) => {
        settings.caption_opening = value;
        await flushDatasetSettings();
        Object.assign(d, await api('/api/dataset'));
        rerender();
    };
    const apply = (button) => act(button, async () => {
        const result = await api('/api/opening/apply', 'POST');
        toast(result.changed ? `${result.changed} description${result.changed === 1 ? '' : 's'} updated.` : 'Every description already has it.');
        Object.assign(d, await api('/api/dataset'));
        rerender();
    });
    const idea = openingIdea && h('div', { class: 'notice', style: 'margin-top:8px' },
        h('b', null, 'Suggested: '), openingIdea.opening,
        h('div', { class: 'hint', style: 'margin:4px 0 8px' }, `From the Style and medium notes of ${openingIdea.based_on} captioned images. Nothing has been changed yet.`),
        h('div', { class: 'row' },
            h('button', { class: 'small', title: 'Sets this as the caption opening and puts it on every description that exists. You can still edit it in the box afterwards.',
                onclick: (e) => act(e.target, async () => { await save(openingIdea.opening); await api('/api/opening/apply', 'POST'); openingIdea.usedOpening = true; Object.assign(d, await api('/api/dataset')); rerender(); }) }, openingIdea.usedOpening ? '✓ Used for the descriptions' : 'Use for the descriptions'),
            h('button', { class: 'quiet small', onclick: () => { openingIdea = null; rerender(); } }, 'Dismiss')),
        openingIdea.tags.length || openingIdea.unknown_tags.length ? h('div', { style: 'margin-top:10px' },
            h('b', null, 'Closest tags: '), openingIdea.tags.length ? openingIdea.tags.join(', ') : 'none the tagger knows',
            openingIdea.unknown_tags.length ? h('span', { class: 'hint' }, ` (left out, not real tags: ${openingIdea.unknown_tags.join(', ')})`) : null,
            openingIdea.tags_checked ? null : h('span', { class: 'hint' }, ' (not checked against the tagger\'s list, because the tagger is not downloaded yet)'),
            openingIdea.tags.length ? h('div', { class: 'row', style: 'margin-top:6px' },
                h('button', { class: 'small', title: 'Adds these to "Other tags to always put first" in the Pantry\'s Label Maker, after the trigger word, and applies the lists to the tag files.',
                    onclick: (e) => act(e.target, async () => {
                        const have = (settings.tags_first || '').split(',').map((t) => t.trim()).filter(Boolean);
                        settings.tags_first = [...new Set([...have, ...openingIdea.tags])].join(', ');
                        await flushDatasetSettings();
                        const result = await api('/api/tagger/apply', 'POST');
                        openingIdea.usedTags = true;
                        toast(`Added to the first tags. ${result.changed} tag file${result.changed === 1 ? '' : 's'} updated.`);
                        rerender();
                    }) }, openingIdea.usedTags ? '✓ Used for the tag files' : 'Use for the tag files')) : null) : null);
    return h('div', { class: 'field' },
        h('label', { title: 'Put your trigger word and any fixed style words here. The code adds them as the first sentence of every description, after the model has finished, so the model cannot reword them and the recipe\'s banned words do not apply to them.' },
            'Caption opening', h('span', { class: 'plain' }, 'the same first sentence on every description, added by the app')),
        h('input', { type: 'text', value: settings.caption_opening || '', placeholder: 'for example: KountKandy, painterly and soft shading', onchange: (e) => act(null, () => save(e.target.value)) }),
        h('p', { class: 'hint', style: 'margin-top:4px' }, preview,
            d.opening_missing ? ` ${d.opening_missing} description${d.opening_missing === 1 ? ' does' : 's do'} not have it yet.` : ''),
        h('div', { class: 'row', style: 'margin-top:6px' },
            h('button', { class: 'quiet small', disabled: !d.captioned, title: 'Puts the opening on every description that exists, replacing an earlier opening. With the box empty, it takes the opening off.', onclick: (e) => apply(e.target) }, 'Put it on the existing descriptions'),
            h('button', { class: 'quiet small', title: 'The Captioner reads the Style and medium notes it wrote for this dataset and proposes the style words most of them share. You decide whether to use them.',
                onclick: (e) => act(e.target, async () => { openingIdea = await api('/api/opening/suggest', 'POST'); rerender(); }) }, 'Suggest style words')),
        idea);
}

// Thinking: the model reasons before it answers. It is used where the image is read (the look step and
// Sweet Talk), never for composing or yes/no checks. Thinking is paid for out of the reply's token limit,
// so it gets its own allowance on top.
function thinkingRows(settings, patchDataset, rerender) {
    const caps = App.caps || {};
    const control = caps.thinking_control;
    const on = !!settings.sampling.thinking;
    const room = settings.sampling.max_tokens_thinking || 2048;
    const how = control
        ? 'CandyCaption switches it on for the look step and Sweet Talk, and off for everything else.'
        : (caps.tested
            ? 'This server takes no per-request switch, so thinking follows the model\'s own setting there. Tick this when that setting is on, and every request gets room for it.'
            : 'Press Test connection in the Candy Shop to find out whether this server can switch thinking per request.');
    const value = h('input', { type: 'number', min: 256, max: 16000, step: 256, value: room, disabled: !on,
        onchange: (e) => patchDataset({ sampling: { max_tokens_thinking: Math.max(256, Number(e.target.value) || 2048) } }) });
    return [
        h('label', { class: 'check', title: how },
            h('input', { type: 'checkbox', checked: on, onchange: (e) => { patchDataset({ sampling: { thinking: e.target.checked } }); settings.sampling.thinking = e.target.checked; rerender(); } }),
            'Thinking', h('span', { class: 'plain' }, 'the model reasons before it reads the image: slower, can catch more')),
        on ? h('div', { class: 'slider-row' + (on ? '' : ' grayed') }, h('span', { title: 'Extra tokens allowed for thinking, on top of the limits above. If a reply still comes back empty, CandyCaption asks once more with double the room.' }, 'Thinking room (tokens)'),
            h('span', { class: 'hint' }, how), value) : null,
    ];
}
