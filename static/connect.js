// Candy Shop (Connect): pick the model server and models, and test what the server supports.
// Layout (style guide, section 6): halves. Left, the model server and, behind "Advanced", the taggers' downloads and
// the token counter. Right, what the server takes, the model settings every step uses, and the finish sound.

(function () {
    const panel = $('#panel-connect');
    let models = [];
    let findings = null;
    let advancedOpen = false;

    async function save(patch) {
        const data = await api('/api/settings', 'PUT', patch);
        Object.assign(App, { settings: data.settings, caps: data.caps });
        refreshHeader();
    }

    async function loadModels(button) {
        await act(button, async () => {
            models = (await api('/api/connect/models', 'POST')).models;
            if (!models.length) toast('The server is up but lists no models. Load one there first.', true);
            render();
        });
    }

    function modelSelect(key, emptyLabel) {
        const current = App.settings[key] || '';
        const options = [...new Set([...(current ? [current] : []), ...models])];
        return h('select', { onchange: (e) => act(null, () => save({ [key]: e.target.value }).then(render)) },
            h('option', { value: '' }, emptyLabel),
            options.map((m) => h('option', { value: m, selected: m === current }, m)));
    }

    const head = (title, plain) => h('div', { class: 'card-head' }, h('h2', null, title, plain ? h('span', { class: 't-plain' }, plain) : null));

    function serverCard() {
        const s = App.settings, profile = App.backends[s.backend] || {};
        const backend = h('select', {
            onchange: (e) => act(null, async () => {
                models = []; findings = null;
                await save({ backend: e.target.value, base_url: App.backends[e.target.value].default_url, model: '', verifier_model: '', critic_model: '' });
                render();
            }),
        }, Object.entries(App.backends).map(([id, b]) => h('option', { value: id, selected: id === s.backend }, b.name)));
        const keyPlain = profile.api_key === 'required' ? 'required by this backend' : profile.api_key === 'none' ? 'not used by this backend' : 'optional';
        const test = h('button', {
            onclick: (e) => act(e.target, async () => {
                e.target.textContent = 'Sending one tiny image…';
                const data = await api('/api/connect/test', 'POST');
                Object.assign(App, { settings: data.settings, caps: data.caps });
                findings = data.lines;
                if (data.models.length) models = data.models;
                refreshHeader();
                render();
            }),
        }, 'Test connection');
        return h('div', { class: 'card' },
            head('Model server', 'where your models live'),
            h('p', { class: 't-help' }, 'Images only ever go to the server you connect here, normally on this PC.'),
            h('div', { class: 'fields' },
                field('Backend', backend),
                field('Base URL', h('input', { type: 'text', value: s.base_url, onchange: (e) => act(null, () => { findings = null; return save({ base_url: e.target.value.trim() }).then(render); }) }))),
            field('API key', h('input', { type: 'password', value: s.api_key, disabled: profile.api_key === 'none', placeholder: profile.api_key === 'required' ? 'sk-unsloth-…' : '',
                onchange: (e) => act(null, () => save({ api_key: e.target.value.trim() })) }), { plain: keyPlain }),
            h('div', { class: 'fields' },
                field('Captioner', modelSelect('model', 'choose a model…'), { plain: 'checks the tags and writes the captions' }),
                field('Taste Tester', modelSelect('verifier_model', 'same as the captioner'), { plain: 'for Flavor Profile only',
                    help: 'Answers whether each image fits the set\'s style. A second model gives a real second opinion.' }),
                field('Caption critic', modelSelect('critic_model', 'same as the captioner'), { plain: 'for Bad Apples in Taste Test only',
                    help: 'Checks finished captions against the image. Pick a model from another family than the captioner: the model that wrote a caption tends to agree with its own misreadings.' })),
            field('Requests at once', h('div', { class: 'with-unit' },
                h('input', { type: 'number', class: 'narrow', min: 1, max: 8, step: 1, value: s.requests_at_once || 4,
                    onchange: (e) => act(null, () => save({ requests_at_once: Math.min(8, Math.max(1, Math.round(Number(e.target.value)) || 4)) }).then(render)) }),
                h('span', null, 'at the same time')),
                { plain: 'every batch', help: '1 to 8. Match LM Studio\'s Max Concurrent Predictions (default 4); more only wait in its queue.' }),
            findings ? h('ul', { class: 'findings well' }, findings.map((line) => h('li', { class: line.ok === true ? 'yes' : line.ok === false ? 'no' : '' }, line.text))) : null,
            profile.notes ? notice('info', `${profile.name}:`, profile.notes) : null,
            h('div', { class: 'card-foot' }, test, h('button', { class: 'quiet', onclick: (e) => loadModels(e.target) }, 'Load model list')));
    }

    // Rarely changed: where the tagger comes from, and the trainer's token limit.
    function advancedCard() {
        const s = App.settings;
        const tokenizerStatus = h('span', { class: 't-meta' }, 'checking…');
        api('/api/tokenizer').then((t) => {
            tokenizerStatus.replaceChildren(t.exact ? chip('ok', 'exact') : chip('warn', 'approximate'), ' ', t.source);
        }).catch(() => {});
        return h('details', { class: 'card', open: advancedOpen, ontoggle: (e) => { advancedOpen = e.target.open; } },
            h('summary', null, h('b', null, 'Advanced'), h('span', { class: 't-plain' }, 'the taggers\' downloads, and the token counter')),
            h('div', { class: 'card-section' },
                h('h3', null, 'Classic tagger', h('span', { class: 't-plain' }, 'the one tagger of the Classic system in Label Maker (Tags)')),
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Only for the Classic tagging system; Hybrid B uses the three taggers below and ignore the folder and download boxes here. It runs inside CandyCaption, not on your model server, and is downloaded once (about 1.3 GB) the first time you tag with Classic. How sure it must be is set in Label Maker (Tags).'),
                field('Local tagger folder', h('input', { type: 'text', value: s.tagger_path, placeholder: 'leave empty to download', onchange: (e) => act(null, () => save({ tagger_path: e.target.value.trim() }).then(render)) }),
                    { plain: 'optional, Classic only', help: 'A folder holding model.onnx and selected_tags.csv.' }),
                h('div', { class: 'fields' },
                    field('Runs on', h('select', { onchange: (e) => act(null, () => save({ tagger_device: e.target.value })) },
                        [['auto', 'The graphics card, else the CPU'], ['cpu', 'Always the CPU']].map(([value, label]) => h('option', { value, selected: (s.tagger_device || 'auto') === value }, label))),
                        { help: 'Classic needs about 2 GB of video memory. This one setting also applies to the hybrid taggers.' }),
                    field('Download from', h('input', { type: 'text', value: s.tagger_repo, onchange: (e) => act(null, () => save({ tagger_repo: e.target.value.trim() }).then(render)) }),
                        { plain: 'Hugging Face, Classic only' }))),
            h('div', { class: 'card-section' },
                h('h3', null, 'Hybrid taggers', h('span', { class: 't-plain' }, 'for Hybrid B in Label Maker (Tags)')),
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Three more taggers (PixAI, WD EVA02 Canary, ConvNeXtV2) for the Hybrid B system. They need the extra install (install-taggers.bat) and are downloaded the first time you run them, about 5 GB together. "Runs on" above applies to them too.'),
                field('Hugging Face token', h('input', { type: 'password', value: s.hf_token || '', autocomplete: 'off', placeholder: 'hf_…', onchange: (e) => act(null, () => save({ hf_token: e.target.value.trim() })) }),
                    { plain: 'for ConvNeXtV2 only', help: ['ConvNeXtV2 asks you to log in and agree to its terms on ',
                        h('a', { href: 'https://huggingface.co/animetimm/convnextv2_huge.dbv4-full', target: '_blank', rel: 'noopener' }, 'its page'),
                        ' first. Then make a token under Settings, Access Tokens (type Read) and paste it here. It is kept in the app\'s settings file on this computer and sent only to Hugging Face.'] })),
            h('div', { class: 'card-section' },
                h('h3', null, 'Wrapper Size', h('span', { class: 't-plain' }, 'the token counter')),
                h('p', { class: 't-help', style: 'margin-bottom:12px' }, 'Pantry\'s health check counts tags plus caption against your trainer\'s limit.'),
                h('div', { class: 'fields' },
                    field('Token limit', h('div', { class: 'with-unit' },
                        h('input', { type: 'number', class: 'narrow', min: 32, max: 4096, value: s.token_limit, onchange: (e) => act(null, () => save({ token_limit: Number(e.target.value) || 1024 })) }),
                        h('span', null, 'tokens')), { plain: 'your trainer\'s', help: 'BluFlow\'s own default is 512.' }),
                    field('Download from', h('input', { type: 'text', value: s.tokenizer_repo, onchange: (e) => act(null, () => save({ tokenizer_repo: e.target.value.trim() }).then(render)) }),
                        { plain: 'Hugging Face, first run only' })),
                field('Local tokenizer folder', h('input', { type: 'text', value: s.tokenizer_path, placeholder: 'for example the tokenizer folder BluFlow bundles', onchange: (e) => act(null, () => save({ tokenizer_path: e.target.value.trim() }).then(render)) }),
                    { plain: 'optional, works offline' }),
                h('p', { class: 't-help' }, 'Counting with: ', tokenizerStatus)),
            h('p', { class: 't-meta', style: 'margin-top:24px' }, 'For whoever builds the screens: ',
                h('a', { href: '/styleguide', target: '_blank', rel: 'noopener' }, 'the style and layout reference'), ', every part drawn in both themes.'));
    }

    function stockCard() {
        const profile = App.backends[App.settings.backend] || {}, caps = App.caps;
        const SAMPLING = ['temperature', 'top_p', 'top_k', 'min_p', 'repeat_penalty', 'seed', 'max_tokens', 'thinking'];
        const probs = caps.chat_logprobs ? 'on chat completions' : caps.responses_logprobs ? 'on /v1/responses' : null;
        return h('div', { class: 'card' },
            head('What\'s in Stock', 'the settings this server honors'),
            h('p', { class: 't-help' }, 'A setting the backend ignores is grayed out in Model settings, and is never sent.'),
            h('div', { class: 'chips' }, SAMPLING.map((name) => {
                const yes = name === 'thinking' ? !!caps.thinking_control : (profile.sampling || []).includes(name);
                return yes ? chip('ok', name, { title: 'sent' }) : tag(`– ${name}`, { title: 'not sent to this backend' });
            })),
            h('div', { class: 'row', style: 'margin-top:16px' }, h('span', { class: 't-help' }, 'Token probabilities:'),
                probs ? chip('ok', probs) : tag(caps.tested ? 'not available' : 'not tested yet')),
            h('p', { class: 't-meta', style: 'margin-top:4px' }, probs
                ? 'Flavor Profile (Style check) measures from them how sure the Taste Tester is of each yes or no.'
                : 'Without them, Flavor Profile (Style check) reads a plain yes or no from the Taste Tester.'));
    }

    // The model settings every step uses. Recipes hold only the prompts and thinking.
    function modelCard() {
        const s = App.settings, profile = App.backends[s.backend] || {};
        const ms = s.model_settings || {};
        const sent = profile.sampling || [];
        const MODEL_FIELDS = [
            ['temperature', 'Temperature', null, 'any'], ['top_k', 'Top K', null, 1], ['top_p', 'Top P', null, 'any'], ['min_p', 'Min P', null, 'any'],
            ['repeat_penalty', 'Repeat penalty', null, 'any'], ['max_tokens', 'Longest answer', 'tokens', 1],
            ['max_tokens_thinking', 'Thinking room', 'tokens', 1], ['long_side', 'Image long side', 'pixels', 1],
        ];
        const modelField = ([key, label, unit, step]) => {
            const ignored = ['temperature', 'top_k', 'top_p', 'min_p', 'repeat_penalty'].includes(key) && !sent.includes(key);
            const input = h('input', { type: 'number', step, value: ms[key] == null ? '' : ms[key], disabled: ignored,
                placeholder: key === 'repeat_penalty' ? "server's own" : '',
                title: ignored ? 'This model server is not sent this setting. Set it in the server itself.' : '',
                onchange: (e) => act(null, async () => {
                    try {
                        await save({ model_settings: { [key]: e.target.value === '' ? null : Number(e.target.value) } });
                    } catch (err) {
                        e.target.value = ms[key] == null ? '' : ms[key];
                        throw err;
                    }
                }) });
            return field(label, unit ? h('div', { class: 'with-unit' }, input, h('span', null, unit)) : input);
        };
        return h('div', { class: 'card' },
            head('Model settings', 'for every step'),
            h('p', { class: 't-help' }, 'Used by every model step: the tag check, Taste Test, Candy Factory and Sweet Talk. Each run keeps a copy of the values it used.'),
            h('div', { class: 'fields connect-model' }, MODEL_FIELDS.map(modelField)),
            !sent.includes('min_p') && ms.min_p != null ? notice('info', `${profile.name || 'This server'} is not sent Min P.`,
                `To use Min P ${ms.min_p}, set it in the model's own settings there (in LM Studio: My Models, the gear next to the model, Inference).`) : null,
            h('p', { class: 't-meta' }, 'Thinking is set in each recipe, in Label Maker (Tags) and in Sweet Talk.'));
    }

    function soundCard() {
        const level = h('span', { class: 't-meta' }, `${Math.round(soundVolume() * 100)}%`);
        const slider = h('input', { type: 'range', min: 0, max: 1, step: 0.05, value: soundVolume(), disabled: !soundOn(), 'aria-label': 'Volume',
            style: `--fill:${soundVolume() * 100}%`,
            oninput: (e) => { localStorage.setItem('volume', e.target.value); level.textContent = `${Math.round(e.target.value * 100)}%`; e.target.style.setProperty('--fill', `${e.target.value * 100}%`); } });
        return h('div', { class: 'card' },
            head('Gumdrop Bell', 'a sound when a test or a batch finishes'),
            toggle('Play the sound', { checked: soundOn(), onchange: (e) => { setSound(e.target.checked); render(); } }),
            field('Volume', h('div', { class: 'slider' }, slider, level), { attrs: { style: 'margin-top:16px' } }),
            h('div', { class: 'card-foot' }, h('button', { class: 'quiet small', title: 'Plays even when the sound is switched off', onclick: () => playGumdrops(true) }, 'Test sound'),
                h('span', { class: 't-meta' }, 'Kept in this browser. The bell in the header switches it too.')));
    }

    function render() {
        keepFocus(panel, () => panel.replaceChildren(h('div', { class: 'cols halves' },
            h('div', null, serverCard(), advancedCard()),
            h('div', null, stockCard(), modelCard(), soundCard()))));
    }

    App.tabs.connect = { show: render };
})();
