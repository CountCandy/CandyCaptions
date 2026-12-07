// Flavor Profile (Style): which images do not fit the rest of the set.
// Macro pass: source quality from the pixels, no model. Style lens: each image checked against the set's own style.

(function () {
    const panel = $('#panel-style');
    let data = null;
    let ringerResult = null;
    let alike = null;          // pairs that are too similar, from /api/similar
    let shown = 30;

    // How alike a pair must be before it is listed. Kept in this browser; storage can be unavailable.
    function bar(name, fallback) {
        try { const v = parseFloat(localStorage.getItem(`alike-${name}`)); return Number.isFinite(v) ? v : fallback; } catch { return fallback; }
    }
    function setBar(name, value) { try { localStorage.setItem(`alike-${name}`, value); } catch { /* the choice just lasts until the page closes */ } }

    const percent = (p) => `${Math.round(p * 100)}%`;
    const busy = () => data && data.job.state === 'running';

    function thumb(row, size = 64) {
        return h('img', {
            src: thumbUrl(row.id), loading: 'lazy', alt: row.rel, title: 'Click to see the image at full size', class: 'flavor-thumb',
            style: `width:${size}px; height:${size}px`,
            onclick: () => viewImage(row.id, row.rel),
        });
    }

    const head = (title, plain, right = null) => h('div', { class: 'card-head' }, h('h2', null, title, plain ? h('span', { class: 't-plain' }, plain) : null), right);

    // Pick images from the dataset. `chosen` is a Set of ids; `done` gets the final list.
    function pickImages(title, plain, hint, chosen, done) {
        const picked = new Set(chosen);
        const count = h('span', { class: 't-meta' });
        const cards = new Map();
        const refresh = () => {
            count.textContent = `${picked.size} chosen`;
            cards.forEach((card, id) => card.classList.toggle('selected', picked.has(id)));
        };
        const images = App.dataset.images.filter((i) => !i.health.some((b) => b.check === 'unreadable')).sort((a, b) => byName(a.rel, b.rel));
        const grid = h('div', { class: 'tiles' }, images.map((image) => {
            const card = h('div', { class: 'tile', title: image.rel, role: 'button', tabindex: 0,
                onclick: () => { if (picked.has(image.id)) picked.delete(image.id); else picked.add(image.id); refresh(); },
                onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); card.click(); } } },
                h('img', { src: thumbUrl(image.id), loading: 'lazy', alt: image.rel }), h('div', { class: 'name' }, image.rel));
            cards.set(image.id, card);
            return card;
        }));
        let close = () => {};
        close = overlay(h('div', { class: 'modal', style: 'width:min(1200px,100%)' },
            head(title, plain, h('div', { class: 'row' }, count,
                h('button', { class: 'quiet small', onclick: () => { images.forEach((i) => picked.add(i.id)); refresh(); } }, 'All'),
                h('button', { class: 'quiet small', onclick: () => { picked.clear(); refresh(); } }, 'None'),
                h('button', { class: 'small', onclick: () => { close(); done([...picked]); } }, 'Use these'))),
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, hint), grid), { center: true });
        refresh();
    }

    const choose = (which, ids) => act(null, async () => { data = await api(`/api/style/${which}`, 'PUT', { ids }); ringerResult = null; render(); });

    // ---- The left column: what to compare, and the run ----------------------------------------------------

    function setupCard() {
        const redo = h('input', { type: 'checkbox' });
        const go = h('button', {
            disabled: busy() || !data.can_run, title: data.can_run ? '' : `Needs at least ${data.min_set} images, or some target images`,
            onclick: (e) => act(e.target, async () => {
                data.job = await api('/api/style/run', 'POST', { redo: redo.checked });
                render();
            }),
        }, busy() ? 'Checking…' : data.checked ? 'Check the style again' : 'Check the style');
        return h('div', { class: 'card' },
            head('Odd One Out', 'the style check'),
            h('p', { class: 't-help' }, data.targets.length
                ? 'The style is written from your target images, then the model answers one question per image: is this made in that style?'
                : 'The model writes a style note per image and sums them up into the set\'s style, then answers one question per image: is this made in that style?'),
            h('div', { class: 'card-section' },
                h('h3', null, 'Pick and Mix', h('span', { class: 't-plain' }, 'which images are checked')),
                h('p', { class: 't-help' }, data.selection ? `${data.count} of ${data.total} images chosen. Everything on this tab except Two of a Kind applies to those only.` : `All ${data.total} images.`),
                h('div', { class: 'row', style: 'margin-top:8px' },
                    h('button', { class: 'quiet small', disabled: busy(), onclick: () => pickImages('Pick and Mix', 'only these images are compared and ranked',
                        'Pick the images to look for an odd one out among. Everything on this tab then applies to these only.',
                        data.rows.map((r) => r.id), (ids) => choose('selection', ids.length === data.total ? null : ids)) }, 'Choose images'),
                    data.selection ? h('button', { class: 'quiet small', disabled: busy(), onclick: () => choose('selection', null) }, 'Check all again') : null)),
            h('div', { class: 'card-section' },
                h('h3', null, 'Gold Standard', h('span', { class: 't-plain' }, 'the style you are aiming for')),
                data.targets.length
                    ? h('div', { class: 'row' }, data.targets.slice(0, 8).map((t) => thumb(t, 40)), data.targets.length > 8 ? h('span', { class: 't-meta' }, `and ${data.targets.length - 8} more`) : null)
                    : h('p', { class: 't-help' }, 'None set: the style is whatever most images share. Mark a few, and every image is measured against those instead.'),
                h('div', { class: 'row', style: 'margin-top:8px' },
                    h('button', { class: 'quiet small', disabled: busy(), onclick: () => pickImages('Gold Standard', 'the style you are aiming for',
                        'Pick one to five images that are exactly the style you want. The set\'s style is then written from these alone, and every image is checked against it.',
                        data.targets.map((t) => t.id), (ids) => choose('targets', ids)) }, data.targets.length ? 'Change' : 'Mark target images'),
                    data.targets.length ? h('button', { class: 'quiet small', disabled: busy(), onclick: () => choose('targets', []) }, 'Clear') : null)),
            h('div', { class: 'card-section' },
                data.checked ? h('label', { class: 'choice' }, redo, h('span', null, 'Write the style notes again too')) : null,
                h('div', { class: 'progress', role: 'status', 'aria-live': 'polite' },
                    h('div', { class: 'progress-top' }, h('span', { id: 'styleFlavor' }), h('span', { class: 't-meta', id: 'stylePercent' })),
                    h('div', { class: 'progress-bar' }, h('i', { id: 'styleBar', style: 'width:0%' })))),
            h('div', { class: 'card-foot' }, go,
                h('span', { class: 't-meta' }, App.settings.model ? `with ${App.settings.model}` : 'No model chosen yet: pick one in Candy Shop (Connect).')));
    }

    function ringerCard() {
        const input = h('input', { type: 'text', placeholder: 'C:\\other\\drawing.png', 'aria-label': 'Path of the ringer image' });
        const slot = h('div');
        const show = () => {
            const r = ringerResult;
            if (!r) return;
            const caught = r.model_rank != null && r.match < 0.5;
            slot.replaceChildren(h('div', { class: 'well', style: 'margin-top:12px' },
                r.model_rank != null
                    ? h('p', null, h('b', null, `By the model: place ${r.model_rank} of ${r.count + 1}`), ` (${percent(r.match)} that it fits). `,
                        caught ? 'The check caught it.' : 'The check did not catch it, so do not rely on the model\'s ranking for this kind of difference.')
                    : h('p', { class: 't-help' }, 'Check the style first to test the model\'s part.'),
                h('p', null, h('b', null, `By the pixels: place ${r.pixel_rank} of ${r.count + 1}`), r.pixels.reasons.length ? ` (${r.pixels.reasons.join(', ')}).` : ' (palette, light and texture like the rest).'),
                r.macro.length ? h('p', null, h('b', null, 'Quality Control: '), r.macro.map((f) => f.detail).join('; '), '.') : null));
        };
        show();
        return h('div', { class: 'card' },
            head('Plant a Ringer', 'test the check'),
            h('p', { class: 't-help' }, 'An image you know does not belong is ranked against this set, never added to it. If it does not come out near the top, do not trust the ranking for that kind of difference.'),
            field('Image path', input),
            h('div', { class: 'card-foot', style: 'margin-top:0' },
                h('button', { class: 'quiet', disabled: busy(), onclick: (e) => act(e.target, async () => { e.target.textContent = 'Checking…'; ringerResult = await api('/api/style/ringer', 'POST', { path: input.value }); show(); e.target.textContent = 'Rank this image'; }) }, 'Rank this image')),
            slot);
    }

    // ---- The right column: the findings ---------------------------------------------------------------

    function macroCard() {
        return h('div', { class: 'card' },
            head('Quality Control', 'source quality, from the pixels, no model'),
            h('p', { class: 't-help' }, 'Each image is compared with the rest of this folder, so compression or softness the whole set shares is not flagged.'),
            !data.enough ? notice('info', `This needs at least ${data.min_set} images to compare.`, `${data.count} ${data.count === 1 ? 'is' : 'are'} being checked.`)
            : data.macro.length
                ? data.macro.map((row) => h('div', { class: 'flavor-row' },
                    thumb(row), h('div', { style: 'min-width:0' }, h('b', null, row.rel),
                        h('div', { class: 'chips', style: 'margin-top:4px' }, row.macro.map((flag) => chip('warn', flag.name, { title: flag.detail }))),
                        h('p', { class: 't-help', style: 'margin-top:4px' }, row.macro.map((flag) => flag.detail).join('; ')))))
                : notice('ok', 'No image stands apart', 'in sharpness, resolution, compression or grain.'));
    }

    function oddRow(row) {
        const whySlot = h('p', { class: 't-help', style: 'margin-top:4px' }, row.why ? ['How it differs: ', row.why] : null);
        const byModel = row.match != null && row.match < 0.5;
        return h('div', { class: 'flavor-row' },
            thumb(row, 96),
            h('div', { style: 'min-width:0' },
                h('b', null, row.rel),
                h('div', { class: 'chips', style: 'margin-top:4px' },
                    row.target ? chip('ok', 'target', { title: 'One of your target images' }) : null,
                    row.match != null ? (byModel ? chip('bad', `model: ${percent(row.match)} that it fits`, { title: row.measured ? 'Probability the model says this image is in the set\'s style' : 'A plain yes or no; this server gives no probabilities' })
                        : tag(`model: ${percent(row.match)} that it fits`)) : null,
                    row.pixels.reasons.length ? chip('warn', `pixels: ${row.pixels.reasons.join(', ')}`, { title: 'Palette, light and texture against its nearest neighbors in the set' }) : null),
                row.note ? h('p', { class: 't-help', style: 'margin-top:4px' }, 'Its style note: ', row.note) : null,
                whySlot),
            h('button', {
                class: 'quiet small', title: 'Shows this image to the model next to three typical ones and asks how it differs', disabled: busy(),
                onclick: (e) => act(e.target, async () => {
                    e.target.textContent = 'Comparing…';
                    row.why = (await api('/api/style/explain', 'POST', { id: row.id })).why;
                    whySlot.replaceChildren('How it differs: ', row.why);
                    e.target.textContent = 'Ask again';
                }),
            }, row.why ? 'Ask again' : 'How does it differ?'));
    }

    function oddCard() {
        const made = data.made && data.made.model;
        const taster = made && data.made.verifier_model && data.made.verifier_model !== data.made.model ? ` · Taste Tester: ${data.made.verifier_model}` : '';
        const ranked = data.rows.slice().sort((a, b) => (a.match ?? 2) - (b.match ?? 2) || b.pixels.z - a.pixels.z);
        return h('div', { class: 'card' },
            head('Odd One Out', 'the images least like the set'),
            data.card ? h('div', { class: 'well', style: 'margin-bottom:12px' }, h('b', null, data.made.targets ? 'The target style: ' : 'This set\'s style: '), data.card,
                h('div', { class: 't-meta', style: 'margin-top:4px' }, `From ${data.made.count} images on ${new Date(data.made.at * 1000).toLocaleString()}. Captioner: ${data.made.model}${taster}`)) : null,
            data.checked ? (data.odd.length
                ? [h('h3', { class: 'flavor-sub' }, `${data.odd.length} image${data.odd.length === 1 ? '' : 's'} to look at, least like the set first`), data.odd.map(oddRow)]
                : notice('ok', 'Nothing stands out.', 'Every image fits the set\'s style, by the model and by the pixels.'))
                : data.odd.length ? [h('h3', { class: 'flavor-sub' }, 'By the pixels alone, before the style check'), data.odd.map(oddRow)]
                    : h('p', { class: 't-help' }, 'Not checked yet. Click "Check the style" on the left; the result is a ranking for your eye, not a verdict.'),
            data.checked ? h('details', { style: 'margin-top:16px' },
                h('summary', null, `Every image, least like the set first (${data.rows.length})`),
                h('div', { class: 'table-wrap' }, h('table', null,
                    h('thead', null, h('tr', null, h('th'), h('th', null, 'Image'), h('th', { class: 'num' }, 'Model: fits'), h('th', null, 'Pixels'), h('th', null, 'Style note'))),
                    h('tbody', null, ranked.map((row) => h('tr', null,
                        h('td', { style: 'width:52px' }, thumb(row, 40)), h('td', null, row.rel),
                        h('td', { class: 'num' }, row.match != null ? percent(row.match) : '–'),
                        h('td', null, row.pixels.reasons.join(', ') || h('span', { class: 't-meta' }, 'like the rest')),
                        h('td', { class: 't-help' }, row.note || ''))))))) : null);
    }

    function alikeCard() {
        if (!alike) return h('div', { class: 'card' }, head('Two of a Kind', 'images or captions that are too alike'), h('p', { class: 't-help' }, 'Comparing the batch…'));
        const bars = { picture: bar('picture', 0.9), caption: bar('caption', 0.6) };
        const list = h('div');
        const fill = () => {
            const hits = alike.pairs.filter((p) => (p.picture != null && p.picture >= bars.picture) || (p.caption != null && p.caption >= bars.caption));
            const row = (pair) => {
                const byPicture = pair.picture != null && pair.picture >= bars.picture;
                const byCaption = pair.caption != null && pair.caption >= bars.caption;
                const side = (image, text) => h('div', { class: 'flavor-side' }, thumb(image, 96),
                    h('div', { style: 'min-width:0; flex:1' }, h('b', { style: 'overflow-wrap:anywhere' }, image.rel),
                        byCaption && text ? h('p', { class: 't-help flavor-caption' }, text) : null));
                return h('div', { class: 'flavor-pair' },
                    h('div', { class: 'spread', style: 'margin-bottom:8px' },
                        h('div', { class: 'chips' },
                            pair.picture != null ? (byPicture ? chip('warn', `pictures ${percent(pair.picture)} alike (${pair.kind_name})`, { title: 'How alike the two pictures are, from small grayscale copies' })
                                : tag(`pictures ${percent(pair.picture)} alike`)) : null,
                            pair.caption != null ? (byCaption ? chip('warn', `captions ${percent(pair.caption)} alike`, { title: 'Words that nearly every caption uses count for little.' })
                                : tag(`captions ${percent(pair.caption)} alike`)) : null),
                        h('button', { class: 'quiet small', title: 'Stops listing this pair. Nothing is deleted or changed.',
                            onclick: (e) => act(e.target, async () => {
                                await api('/api/similar/fine', 'PUT', { a: pair.a.id, b: pair.b.id });
                                alike.pairs = alike.pairs.filter((p) => p !== pair); alike.dismissed += 1; fill();
                            }) }, 'These are fine')),
                    h('div', { class: 'fields' }, side(pair.a, pair.captions && pair.captions[0]), side(pair.b, pair.captions && pair.captions[1])));
            };
            list.replaceChildren(
                hits.length ? h('h3', { class: 'flavor-sub' }, `${hits.length} pair${hits.length === 1 ? '' : 's'} to look at, most alike first`) : null,
                hits.length ? hits.slice(0, shown).map(row) : notice('ok', 'No pair is this alike.', 'Lower a slider to see looser matches.'),
                hits.length > shown ? h('div', { class: 'card-foot' }, h('button', { class: 'quiet', onclick: () => { shown += 30; fill(); } }, `Show more (${hits.length - shown} left)`)) : null,
                alike.more ? h('p', { class: 't-meta', style: 'margin-top:8px' }, `${alike.more} looser pairs are not listed. Deal with the closest ones first.`) : null,
                alike.dismissed ? h('p', { class: 't-meta', style: 'margin-top:8px' }, `${alike.dismissed} pair${alike.dismissed === 1 ? '' : 's'} marked as fine. `,
                    h('a', { href: '#', onclick: (e) => { e.preventDefault(); act(null, async () => { alike = await api('/api/similar/fine', 'DELETE'); render(); }); } }, 'List them again')) : null);
        };
        const slider = (name, label, floor, help) => {
            const value = h('span', { class: 't-meta' }, percent(bars[name]));
            const fillOf = (v) => `${((v - floor) / (1 - floor)) * 100}%`;
            return field(label, h('div', { class: 'slider' },
                h('input', { type: 'range', min: floor, max: 1, step: 0.01, value: bars[name], 'aria-label': label, style: `--fill:${fillOf(bars[name])}`,
                    oninput: (e) => { bars[name] = parseFloat(e.target.value); value.textContent = percent(bars[name]); e.target.style.setProperty('--fill', fillOf(bars[name])); setBar(name, e.target.value); shown = 30; fill(); } }),
                value), { help });
        };
        fill();
        return h('div', { class: 'card' },
            head('Two of a Kind', 'images or captions that are too alike'),
            h('p', { class: 't-help' }, `Near-copies get learned several times over. All ${alike.images} images and ${alike.captions} captions in the folder are compared with each other, without the model. It does not see the same pose drawn differently, and nothing is deleted.`),
            h('div', { class: 'fields' },
                slider('picture', 'Pictures', alike.picture_floor, 'Resized, recolored, mirrored, cropped or partly changed. Raise it for plain, centered sets.'),
                slider('caption', 'Captions', alike.caption_floor, 'Two captions that say nearly the same thing.')),
            list);
    }

    function showProgress() {
        const bar = $('#styleBar');
        if (!bar || !data) return;
        const job = data.job;
        const idle = data.checked ? `${data.checked} of ${data.count} images checked against the ${data.made.targets ? 'target' : "set's"} style.` : `${data.count} images, not checked yet.`;
        bar.style.width = job.state === 'running' ? `${job.total ? Math.min(100, (job.done / job.total) * 100) : 0}%` : (job.state === 'done' ? '100%' : '0%');
        // The count is per step ("12 of 33 images"), so two passes over 33 images never read as 66 images.
        $('#stylePercent').textContent = job.state === 'running' && job.step_total ? `${job.step_done} of ${job.step_total} images` : '';
        const stage = job.steps > 1 && job.step_number ? `Step ${job.step_number} of ${job.steps}: ` : '';
        $('#styleFlavor').textContent = job.state === 'running' ? `${stage}${job.step || 'Warming up'}…` : (job.message || idle);
    }

    function render() {
        if (needsDataset(panel)) return;
        if (!data) { panel.replaceChildren(h('div', { class: 'empty' }, 'Measuring the batch…')); return; }
        panel.replaceChildren(h('div', { class: 'cols side-left' },
            h('div', null, setupCard(), ringerCard()),
            h('div', null, macroCard(), oddCard(), alikeCard())));
        showProgress();
    }

    on('style_progress', (event) => {
        if (!data) return;
        const before = data.job.state;
        data.job = event;
        if (event.state !== 'running' && before === 'running') {
            if (event.state === 'done') playGumdrops();
            if (event.state === 'failed') toast(event.message, true);
            act(null, async () => { data = await api('/api/style'); if (App.tab === 'style') render(); });
        } else if (App.tab === 'style') showProgress();
    });
    window.addEventListener('resize', debounce(() => { if (App.tab === 'style') showProgress(); }, 150));

    App.tabs.style = {
        show: () => act(null, async () => {
            if (App.dataset.open) {
                data = await api('/api/style');
                render();
                alike = await api('/api/similar');      // compares every pair, so it comes after the rest is on screen
                shown = 30;
            }
            render();
        }),
        reset: () => { data = null; ringerResult = null; alike = null; },
    };
})();
