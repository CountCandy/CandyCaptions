// Candy Shop (Connect): pick the model server and models, and test what the server supports.

(function () {
    const panel = $('#panel-connect');
    let models = [];
    let findings = null;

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

    function render() {
        const s = App.settings, profile = App.backends[s.backend] || {}, caps = App.caps;
        const SAMPLING = ['temperature', 'top_p', 'top_k', 'min_p', 'repeat_penalty', 'seed', 'max_tokens', 'thinking'];
        const probs = caps.chat_logprobs ? 'on chat completions' : caps.responses_logprobs ? 'on /v1/responses' : null;

        const server = h('div', { class: 'card' },
            h('h2', null, candy('Model server', 'where your models live')),
            h('p', { class: 'hint', style: 'margin-bottom:14px' }, 'Images only ever go to the server you connect here, normally on this PC.'),
            h('div', { class: 'grid2' },
                h('div', { class: 'field' }, h('label', null, 'Backend'),
                    h('select', {
                        onchange: (e) => act(null, async () => {
                            models = []; findings = null;
                            await save({ backend: e.target.value, base_url: App.backends[e.target.value].default_url, model: '', verifier_model: '' });
                            render();
                        }),
                    }, Object.entries(App.backends).map(([id, b]) => h('option', { value: id, selected: id === s.backend }, b.name)))),
                h('div', { class: 'field' }, h('label', null, 'Base URL'),
                    h('input', { type: 'text', value: s.base_url, onchange: (e) => act(null, () => { findings = null; return save({ base_url: e.target.value.trim() }).then(render); }) }))),
            h('div', { class: 'field' + (profile.api_key === 'none' ? ' grayed' : '') },
                h('label', null, 'API key', h('span', { class: 'plain' }, profile.api_key === 'required' ? 'required by this backend' : profile.api_key === 'none' ? 'not used by this backend' : 'optional')),
                h('input', { type: 'password', value: s.api_key, placeholder: profile.api_key === 'required' ? 'sk-unsloth-…' : '', onchange: (e) => act(null, () => save({ api_key: e.target.value.trim() })) })),
            h('div', { class: 'grid2' },
                h('div', { class: 'field' }, h('label', null, candy('Captioner', 'the model that describes each image')), modelSelect('model', 'choose a model…')),
                h('div', { class: 'field' }, h('label', null, candy('Taste Tester', 'verifier model for field checks')), modelSelect('verifier_model', 'same as the captioner'))),
            h('p', { class: 'hint', style: 'margin:-4px 0 12px' }, 'The Taste Tester re-checks doubtful fields with short yes or no questions. A second model gives a real second opinion; left on "same as the captioner", the captioner checks its own work.'),
            h('div', { class: 'field' },
                h('label', { for: 'requestsAtOnce', title: 'Used by the new steps, starting with Taste Test (Test bench). The old Candy Factory (Run) keeps its own Batch Size until it is rebuilt.' },
                    'Requests at once', h('span', { class: 'plain' }, 'images sent to the server at the same time')),
                h('div', { class: 'row' },
                    h('input', { id: 'requestsAtOnce', type: 'number', min: 1, max: 8, step: 1, value: s.requests_at_once || 4, style: 'width:96px',
                        onchange: (e) => act(null, () => save({ requests_at_once: Math.min(8, Math.max(1, Math.round(Number(e.target.value)) || 4)) }).then(render)) }),
                    h('span', { class: 'hint' }, '1 to 8. Match LM Studio\'s Max Concurrent Predictions (default 4); more only wait in its queue.'))),
            h('div', { class: 'row' },
                h('button', { class: 'quiet', onclick: (e) => loadModels(e.target) }, 'Load model list'),
                h('button', {
                    onclick: (e) => act(e.target, async () => {
                        e.target.textContent = 'Sending one tiny image…';
                        const data = await api('/api/connect/test', 'POST');
                        Object.assign(App, { settings: data.settings, caps: data.caps });
                        findings = data.lines;
                        if (data.models.length) models = data.models;
                        refreshHeader();
                        render();
                    }),
                }, 'Test connection')),
            findings ? h('ul', { class: 'findings', style: 'margin-top:14px' },
                findings.map((line) => h('li', { class: line.ok === true ? 'yes' : line.ok === false ? 'no' : '' }, line.text))) : null,
            profile.notes ? h('p', { class: 'hint', style: 'margin-top:12px' }, profile.notes) : null);

        const honors = h('div', { class: 'card' },
            h('h2', null, candy('What\'s in Stock', 'the settings this server honors')),
            h('p', { class: 'hint', style: 'margin-bottom:10px' }, 'A setting the backend ignores is grayed out here and in the sampling controls, and is never sent.'),
            h('div', { class: 'chips' }, SAMPLING.map((name) => {
                const yes = name === 'thinking' ? !!caps.thinking_control : (profile.sampling || []).includes(name);
                return h('span', { class: 'chip ' + (yes ? 'good' : 'neutral grayed'), title: yes ? 'sent' : 'not sent to this backend' }, yes ? '✓' : '–', ' ', name);
            })),
            h('p', { style: 'margin-top:12px' }, 'Token probabilities: ',
                probs ? h('span', { class: 'chip good' }, '✓ ', probs) : h('span', { class: 'chip neutral' }, '– ', caps.tested ? 'not available' : 'not tested yet')),
            h('p', { class: 'hint', style: 'margin-top:6px' }, probs
                ? 'Mixed Flavors (uncertain words) and measured Taste Check (field check) scores are on.'
                : 'Without them, Mixed Flavors (uncertain words) is off and Taste Check (field checks) falls back to plain yes or no.'));

        const tokenizerStatus = h('span', { class: 'hint' }, 'checking…');
        api('/api/tokenizer').then((t) => {
            tokenizerStatus.replaceChildren(h('span', { class: 'chip ' + (t.exact ? 'good' : 'health') }, t.exact ? '✓ exact' : '≈ approximate'), ' ', t.source);
        }).catch(() => {});
        const labelMaker = h('div', { class: 'card' },
            h('h2', null, candy('Label Maker', 'auto-tagger: writes a tag file for each image')),
            h('p', { class: 'hint', style: 'margin-bottom:10px' }, 'A small tagger model that reads an image and lists Danbooru-style tags. It runs inside CandyCaption, not on your model server, and is downloaded once (about 1.3 GB) the first time you tag. Run it from the Pantry tab.'),
            h('div', { class: 'field' }, h('label', null, 'Local tagger folder', h('span', { class: 'plain' }, 'optional: a folder holding model.onnx and selected_tags.csv')),
                h('input', { type: 'text', value: s.tagger_path, placeholder: 'leave empty to download', onchange: (e) => act(null, () => save({ tagger_path: e.target.value.trim() }).then(render)) })),
            h('div', { class: 'field' }, h('label', { title: 'The tagger needs about 2 GB of video memory. Choose the CPU if the graphics card is full with your models; it is slower but always works.' }, 'Runs on'),
                h('select', { onchange: (e) => act(null, () => save({ tagger_device: e.target.value })) },
                    [['auto', 'The graphics card when it can be used, otherwise the CPU'], ['cpu', 'Always the CPU']].map(([value, label]) => h('option', { value, selected: (s.tagger_device || 'auto') === value }, label)))),
            h('div', { class: 'grid3' },
                h('div', { class: 'field' }, h('label', null, 'Download from', h('span', { class: 'plain' }, 'Hugging Face repo')),
                    h('input', { type: 'text', value: s.tagger_repo, onchange: (e) => act(null, () => save({ tagger_repo: e.target.value.trim() }).then(render)) })),
                h('div', { class: 'field' }, h('label', { title: 'A general tag is written when the tagger is at least this sure. Lower gives more tags and more wrong ones.' }, 'General tags', h('span', { class: 'plain' }, 'how sure, 0 to 1')),
                    h('input', { type: 'number', min: 0.05, max: 0.99, step: 0.05, value: s.tagger_general, onchange: (e) => act(null, () => save({ tagger_general: Math.min(0.99, Math.max(0.05, Number(e.target.value) || 0.35)) })) })),
                h('div', { class: 'field' }, h('label', { title: 'Character names need a higher bar, because a wrong name does more harm than a wrong detail.' }, 'Character tags', h('span', { class: 'plain' }, 'how sure, 0 to 1')),
                    h('input', { type: 'number', min: 0.05, max: 0.99, step: 0.05, value: s.tagger_character, onchange: (e) => act(null, () => save({ tagger_character: Math.min(0.99, Math.max(0.05, Number(e.target.value) || 0.85)) })) }))));

        const tokenizer = h('div', { class: 'card' },
            h('h2', null, candy('Wrapper Size', 'token counter: does each caption fit the trainer\'s limit')),
            h('div', { class: 'field' }, h('label', null, 'Local tokenizer folder', h('span', { class: 'plain' }, 'optional, works offline')),
                h('input', { type: 'text', value: s.tokenizer_path, placeholder: 'for example the tokenizer folder BluFlow bundles', onchange: (e) => act(null, () => save({ tokenizer_path: e.target.value.trim() }).then(render)) })),
            h('div', { class: 'grid2' },
                h('div', { class: 'field' }, h('label', null, 'Download from', h('span', { class: 'plain' }, 'Hugging Face repo, first run only')),
                    h('input', { type: 'text', value: s.tokenizer_repo, onchange: (e) => act(null, () => save({ tokenizer_repo: e.target.value.trim() }).then(render)) })),
                h('div', { class: 'field' }, h('label', null, 'Token limit', h('span', { class: 'plain' }, 'BluFlow default 512')),
                    h('input', { type: 'number', min: 32, max: 4096, value: s.token_limit, onchange: (e) => act(null, () => save({ token_limit: Number(e.target.value) || 512 })) }))),
            h('p', null, 'Now using: ', tokenizerStatus),
            h('p', { class: 'hint', style: 'margin-top:6px' }, 'The limit is the trainer\'s setting, not the model\'s. An approximate count is close enough to warn you; an exact one needs the tokenizer files, which are small and are not the model.'));

        const w = s.score_weights;
        const weight = (key, label) => h('div', { class: 'field' }, h('label', null, candy(FLAGS[key].candy, label)),
            h('input', { type: 'number', step: 0.05, min: 0, max: 1, value: w[key], onchange: (e) => act(null, () => save({ score_weights: { ...App.settings.score_weights, [key]: Number(e.target.value) } })) }));
        const advanced = h('details', { class: 'card' },
            h('summary', null, 'Scoring: how the Sorting Table decides which captions to show first'),
            h('p', { class: 'hint', style: 'margin-bottom:10px' }, 'Each caption gets a doubt score: the four signals below, each multiplied by its weight and added up. A higher weight pushes captions with that problem further up the Sorting Table. The two thresholds set how easily a word or a field gets flagged at all. The defaults are starting points; change them only if the table keeps showing you the wrong things.'),
            h('div', { class: 'grid4' }, weight('uncertain', 'uncertain words'), weight('checks', 'field checks'), weight('tags', 'tag contradictions'), weight('template', 'template repetition')),
            h('div', { class: 'grid2' },
                h('div', { class: 'field' }, h('label', null, 'Flag a word when an alternative reaches', h('span', { class: 'plain' }, 'probability')),
                    h('input', { type: 'number', step: 0.05, min: 0.01, max: 0.5, value: s.uncertain_min_alt, onchange: (e) => act(null, () => save({ uncertain_min_alt: Number(e.target.value) })) })),
                h('div', { class: 'field' }, h('label', null, 'Flag a field when "yes" falls below', h('span', { class: 'plain' }, 'probability')),
                    h('input', { type: 'number', step: 0.05, min: 0.05, max: 0.95, value: s.check_threshold, onchange: (e) => act(null, () => save({ check_threshold: Number(e.target.value) })) }))));

        const level = h('output', null, `${Math.round(soundVolume() * 100)}%`);
        const sounds = h('div', { class: 'card' },
            h('h2', null, candy('Gumdrop Bell', 'a sound when a taste test or a batch finishes')),
            h('label', { class: 'check', style: 'margin-top:10px' },
                h('input', { type: 'checkbox', checked: soundOn(), onchange: (e) => setSound(e.target.checked) }), 'Play the sound'),
            h('div', { class: 'slider-row' + (soundOn() ? '' : ' grayed'), style: 'grid-template-columns: 70px 1fr 48px auto' },
                h('span', null, 'Volume'),
                h('input', { type: 'range', min: 0, max: 1, step: 0.05, value: soundVolume(), disabled: !soundOn(), oninput: (e) => { localStorage.setItem('volume', e.target.value); level.textContent = `${Math.round(e.target.value * 100)}%`; } }),
                level,
                h('button', { class: 'quiet small', title: 'Plays even when the sound is switched off', onclick: () => playGumdrops(true) }, 'Test sound')),
            h('p', { class: 'hint' }, 'Kept in this browser. The bell in the header also switches it on and off.'));

        const reference = h('p', { class: 't-meta' }, 'For whoever builds the screens: ',
            h('a', { href: '/styleguide', target: '_blank', rel: 'noopener' }, 'the style and layout reference'), ', every part drawn in both themes.');
        panel.replaceChildren(h('div', { class: 'grid2' }, h('div', null, server, labelMaker, sounds), h('div', null, honors, tokenizer, advanced, reference)));
    }

    App.tabs.connect = { show: render };
})();
