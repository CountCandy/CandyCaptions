// Pantry (Images): open a folder, run the Freshness Check (health checks), and write each image's hint.

(function () {
    const panel = $('#panel-dataset');
    let filter = null;     // health check key, or null for everything
    let shown = 240;
    let order = localStorage.getItem('pantryOrder') || 'az';
    let size = ['small', 'medium', 'large', 'huge', 'xxl'].includes(localStorage.getItem('pantrySize')) ? localStorage.getItem('pantrySize') : 'small';
    let view = localStorage.getItem('pantryView') === 'grid' ? 'grid' : 'list';

    async function openFolder(path, button) {
        await act(button, async () => {
            if (button) button.textContent = 'Checking every image…';
            App.dataset = await api('/api/dataset/open', 'POST', { path });
            filter = null; shown = 240;
            if (App.tabs.bench.reset) App.tabs.bench.reset();
            if (App.tabs.review.reset) App.tabs.review.reset();
            if (App.tabs.style && App.tabs.style.reset) App.tabs.style.reset();
            refreshHeader();
            render();
            const problems = Object.values(App.dataset.health_summary).reduce((a, b) => a + b, 0);
            toast(`${App.dataset.images.length} images in the jar` + (problems ? `, ${problems} freshness notes to look at.` : ', all fresh.'));
        });
    }

    async function reload() {
        App.dataset = await api('/api/dataset');
        refreshHeader();
        render();
    }

    function browse(input) {
        const body = h('div');
        // With no path the picker opens at your start folder; `roots` asks for the drive list instead.
        const go = (path, roots = false) => act(null, async () => {
            const data = await api('/api/browse?path=' + encodeURIComponent(path) + (roots ? '&roots=true' : ''));
            const isStart = data.path && data.path === data.start_folder;
            body.replaceChildren(
                h('div', { class: 'row', style: 'margin-bottom:10px' },
                    h('code', { class: 'grow' }, data.path || 'Pick a starting place'),
                    data.parent !== null ? h('button', { class: 'quiet small', onclick: () => go(data.parent, !data.parent) }, '↑ Up') : null,
                    data.path ? h('button', { class: 'small', onclick: () => { input.value = data.path; close(); openFolder(data.path); } }, 'Open this folder') : null),
                h('div', { class: 'row', style: 'margin-bottom:10px' },
                    data.path ? h('button', {
                        class: 'quiet small', disabled: isStart, title: 'The folder picker will open here from now on',
                        onclick: (e) => act(e.target, async () => {
                            const saved = await api('/api/settings', 'PUT', { start_folder: data.path });
                            App.settings = saved.settings;
                            toast('The folder picker will start here from now on.');
                            go(data.path);
                        }),
                    }, isStart ? '★ This is your start folder' : '☆ Start here every time') : null,
                    data.start_folder && !isStart ? h('button', { class: 'quiet small', title: data.start_folder, onclick: () => go(data.start_folder) }, '★ Go to start folder') : null,
                    data.path ? h('button', { class: 'quiet small', onclick: () => go('', true) }, 'Drives') : null),
                h('div', { class: 'stack', style: 'max-height:55vh; overflow:auto' },
                    data.folders.length ? data.folders.map((f) => h('button', { class: 'quiet', style: 'width:100%; text-align:left', onclick: () => go(f.path) }, '📁 ', f.name))
                        : h('p', { class: 'hint' }, 'No folders in here.')));
        });
        const close = overlay(h('div', { class: 'modal', style: 'width:min(640px,100%)' }, h('h2', { style: 'margin-bottom:10px' }, 'Choose a dataset folder'), body), { center: true });
        go(App.dataset.open ? '' : input.value.trim());
    }

    function openBar() {
        const d = App.dataset;
        const input = h('input', { type: 'text', placeholder: 'C:\\datasets\\my_lora\\images', value: d.open ? d.folder : '', 'aria-label': 'Dataset folder',
            onkeydown: (e) => { if (e.key === 'Enter') openFolder(input.value); } });
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'The Jar', h('span', { class: 't-plain' }, 'the dataset folder: images, with their tag files next to them'))),
            h('div', { class: 'pantry-open' }, input,
                h('button', { onclick: (e) => openFolder(input.value, e.target) }, d.open ? 'Open' : 'Open folder'),
                h('button', { class: 'quiet', onclick: () => browse(input) }, 'Browse…')),
            (d.recent || []).length ? h('div', { class: 'chips', style: 'margin-top:12px' }, h('span', { class: 't-meta' }, 'Recent:'),
                d.recent.map((path) => tag(path.split(/[\\/]/).filter(Boolean).slice(-3).join('/'), { title: path, onclick: () => openFolder(path) }))) : null,
            d.open ? null : h('div', { class: 'empty' }, 'The jar is empty. Point me at a folder of images.'));
    }

    function healthCard() {
        const d = App.dataset, s = d.settings;
        const total = Object.values(d.health_summary).reduce((a, b) => a + b, 0);
        const saveFolder = (patch) => act(null, async () => { await api('/api/dataset/settings', 'PUT', patch); await reload(); });
        const fixButton = (kind, label) => d.health_summary[kind] ? h('button', {
            class: 'quiet', onclick: (e) => act(e.target, async () => {
                const what = kind === 'sideways' ? 'Save upright copies' : `Fill transparency with ${s.background} and save upright copies`;
                if (!confirm(`${what} of ${d.health_summary[kind]} image(s), in place? The originals are kept in CandyCaption's backup folder.`)) return;
                const result = await api('/api/dataset/fix', 'POST', { kind });
                toast(`${result.fixed} fixed. Originals are in ${result.backup}` + (result.errors.length ? `. ${result.errors.length} could not be fixed.` : '.'), result.errors.length > 0);
                await reload();
            }),
        }, label) : null;
        const fixes = [fixButton('sideways', 'Save every sideways image upright'), fixButton('transparency', 'Fill every transparency')].filter(Boolean);

        return h('div', { class: 'card' },
            h('div', { class: 'card-head' },
                h('h2', null, 'Freshness Check', h('span', { class: 't-plain' }, 'dataset health checks')),
                h('button', { class: 'quiet small', onclick: (e) => act(e.target, async () => { App.dataset = await api('/api/dataset/rescan', 'POST'); refreshHeader(); render(); }) }, 'Check again')),
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, `${d.images.length} images, ${d.captioned} with a caption. `,
                total ? 'Click a badge to see only those images.' : 'Everything looks fresh.'),
            total ? h('div', { class: 'chips' },
                Object.entries(d.health_summary).filter(([, count]) => count).map(([check, count]) => {
                    const one = healthChip(check, d.health_checks[check].why, true);
                    one.append(` · ${count}`);
                    one.classList.add('clickable');
                    one.setAttribute('role', 'button');
                    one.tabIndex = 0;
                    if (filter === check) one.classList.add('selected');
                    one.onclick = () => { filter = filter === check ? null : check; shown = 240; render(); };
                    one.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); one.onclick(); } };
                    return one;
                })) : null,
            filter ? notice('info', `${d.health_checks[filter].name}:`, d.health_checks[filter].why) : null,
            fixes.length ? h('div', { class: 'row', style: 'margin-top:12px' }, fixes) : null,
            h('div', { class: 'card-section' },
                h('h3', null, 'Folder settings'),
                h('div', { class: 'fields', style: '--cols: 3' },
                    field('Size floor', h('div', { class: 'with-unit' },
                        h('input', { type: 'number', class: 'narrow', step: 0.05, min: 0, max: 4, value: s.min_area_mp, onchange: (e) => saveFolder({ min_area_mp: Number(e.target.value) }) }),
                        h('span', null, 'megapixels')), { help: 'Smaller images are flagged.' }),
                    field('Background color', h('input', { type: 'color', value: s.background, onchange: (e) => saveFolder({ background: e.target.value }) }),
                        { help: 'Fills see-through areas, for the model and for the fix.' }),
                    field('Subfolders', toggle('Include them', { checked: !!s.recursive, onchange: (e) => saveFolder({ recursive: e.target.checked }) }))),
                h('p', { class: 't-meta' }, 'Token counts use ', d.tokenizer.source, d.tokenizer.exact ? '.' : '. Set a tokenizer in Candy Shop (Connect), under Advanced, for exact counts.')));
    }

    // The tagger, the tag lists and the tag check live in the Label Maker (Tags) tab. Pantry only notices when
    // tagging finishes, because the tag counts on each image change.
    on('tag_progress', (event) => {
        if (!App.dataset.open) return;
        const was = (App.dataset.tag_job || {}).state;
        App.dataset.tag_job = event;
        if (App.tab === 'dataset' && was === 'running' && event.state !== 'running') reload();
    });

    function grid() {
        const d = App.dataset;
        const images = (filter ? d.images.filter((i) => i.health.some((b) => b.check === filter)) : d.images).slice();
        const sorters = {
            az: (a, b) => byName(a.rel, b.rel),
            za: (a, b) => byName(b.rel, a.rel),
            todo: (a, b) => a.has_caption - b.has_caption || byName(a.rel, b.rel),
            problems: (a, b) => b.health.length - a.health.length || byName(a.rel, b.rel),
        };
        images.sort(sorters[order] || sorters.az);
        const controls = h('div', { class: 'row' },
            segmented([['list', 'List'], ['grid', 'Grid']], view, (value) => { view = value; localStorage.setItem('pantryView', view); render(); }, { label: 'View' }),
            view === 'list' ? segmented([['small', 'S'], ['medium', 'M'], ['large', 'L'], ['huge', 'XL'], ['xxl', 'XXL']], size, (value) => { size = value; localStorage.setItem('pantrySize', size); render(); }, { label: 'Picture size' }) : null,
            h('select', { class: 'pantry-order', 'aria-label': 'Order', onchange: (e) => { order = e.target.value; localStorage.setItem('pantryOrder', order); render(); } },
                [['az', 'File name, A to Z'], ['za', 'File name, Z to A'], ['todo', 'Not captioned first'], ['problems', 'Most freshness notes first']]
                    .map(([value, label]) => h('option', { value, selected: order === value }, label))));
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' },
                h('h2', null, filter ? `${images.length} images: ${d.health_checks[filter].name.toLowerCase()}` : 'All images', h('span', { class: 't-plain' }, `${images.length}`)),
                controls),
            h('p', { class: 't-help', style: 'margin-bottom:12px' }, view === 'list'
                ? 'Write a hint only for an image the model needs help with; it is given to the model as true. Click a picture to see it large; the star pins it to the Sampler Box.'
                : 'Click an image to see it large and give it a hint. The star pins it to the Sampler Box.'),
            hintTip(),
            h('div', { class: view === 'grid' ? 'tiles pantry-tiles' : `pantry-list size-${size}` }, images.slice(0, shown).map((image) => {
                const unreadable = image.health.some((b) => b.check === 'unreadable');
                const pin = h('button', {
                    class: 'pin', 'aria-pressed': String(!!image.pinned), 'aria-label': image.pinned ? 'Unpin' : 'Pin to the Sampler Box',
                    title: image.pinned ? 'Pinned to the Sampler Box: click to unpin' : 'Pin to the Sampler Box (test set)', onclick: (e) => {
                        e.stopPropagation();
                        act(null, async () => {
                            await api('/api/test/pin', 'POST', { id: image.id, pinned: !image.pinned });
                            image.pinned = !image.pinned;
                            pin.setAttribute('aria-pressed', String(image.pinned));
                        });
                    },
                }, '★');
                const open = () => { if (!unreadable) viewImage(image.id, image.rel, image.has_caption ? [['Open in the Sorting Table', () => App.tabs.review.open(image.id)]] : [], { value: image.note, onsave: (saved) => { image.note = saved; render(); } }); };
                const roomy = view === 'list' && ['large', 'huge', 'xxl'].includes(size);     // these need a sharper picture than the small thumbnail
                const picture = unreadable ? h('div', { class: 'img pantry-unreadable' }, 'cannot be read') : h('img', { src: thumbUrl(image.id, roomy ? 'preview' : 'thumb'), loading: 'lazy', alt: image.rel });
                // One badge per kind of problem: an image that is a near duplicate of four others shows it once.
                const kinds = [...new Map(image.health.map((b) => [b.check, { check: b.check, detail: image.health.filter((x) => x.check === b.check).map((x) => x.detail).filter(Boolean).join('; ') }])).values()];
                const badges = kinds.map((b) => {
                    const one = healthChip(b.check, b.detail);
                    if (['sideways', 'transparency'].includes(b.check)) {
                        one.classList.add('clickable');
                        one.title += '. Click to fix this image.';
                        one.onclick = (e) => {
                            e.stopPropagation();
                            act(null, async () => {
                                if (!confirm(`Fix ${image.rel} in place? The original is kept in CandyCaption's backup folder.`)) return;
                                await api('/api/dataset/fix', 'POST', { kind: b.check, id: image.id });
                                await reload();
                            });
                        };
                    }
                    return one;
                });
                const captioned = image.has_caption ? chip('ok', 'caption', { title: 'Has a caption file' }) : null;
                if (view === 'list') {
                    // One row per image with its hint line: fill in only the ones the model needs help with.
                    // A textarea, like every other box for prose, so spell-check extensions such as LanguageTool work in it.
                    const saved = h('span', { class: 't-meta pantry-saved' });
                    const hint = keepSaved(h('textarea', {
                        rows: 4, value: image.note || '', disabled: unreadable, spellcheck: 'true', class: 'pantry-hint',
                        placeholder: 'Hint (optional): tell the model what is in this image',
                        'aria-label': `Hint for ${image.rel}`,
                    }), (text) => act(null, async () => {
                        image.note = (await api(`/api/image/${image.id}/note`, 'PUT', { text })).note;
                        saved.textContent = image.note ? 'saved' : 'cleared';
                    }));
                    return h('div', { class: 'pantry-row' },
                        h('div', { class: 'thumb', title: 'Click to see the image at full size', onclick: open }, picture, unreadable ? null : pin),
                        h('div', { style: 'min-width:0' }, h('b', { title: `${image.width}×${image.height}` }, image.rel), h('div', { class: 'chips', style: 'margin-top:4px' }, captioned, badges)),
                        h('div', { class: 'pantry-hintbox' }, hint, hintPicks(hint)), saved);
                }
                // A tile: the picture, its name, then at most two chips (style guide, image tiles).
                const marks = [...badges, captioned, image.note ? chip('info', 'hint', { title: `Hint: ${image.note}` }) : null].filter(Boolean).slice(0, 2);
                return h('div', { class: 'tile', title: `${image.rel} · ${image.width}×${image.height}`, onclick: open },
                    picture, unreadable ? null : pin,
                    h('div', { class: 'name' }, image.rel),
                    h('div', { class: 'chips' }, marks.length ? marks : tag('no caption')));
            })),
            images.length > shown ? h('div', { class: 'card-foot' }, h('button', { class: 'quiet', onclick: () => { shown += 480; render(); } }, `Show more (${images.length - shown} left)`)) : null);
    }

    // The dataset hint (stored as known_facts): true of every image. Sent with every tag check and caption.
    function factsCard() {
        return h('div', { class: 'card' },
            h('div', { class: 'card-head' }, h('h2', null, 'Dataset hint', h('span', { class: 't-plain' }, 'a hint for every image'))),
            h('p', { class: 't-help' }, 'Write what is true of every image, such as who the character is and the parts the model may misread. Most help for a character or concept dataset; a style dataset rarely needs one. Put each color right next to the thing it belongs to. The same box is in Label Maker (Tags) and Candy Factory (Run).'),
            datasetHintBox());
    }

    // Clean Slate: delete tags and captions across the folder, to start a test over. Hints are never deleted.
    const wipe = { tags: true, captions: true, sheets: true, readings: false };
    const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
    function wipeCard() {
        const picked = () => Object.keys(wipe).filter((key) => wipe[key]);
        const row = (key, label, help) => choice('checkbox', label, { checked: wipe[key], help, onchange: (e) => { wipe[key] = e.target.checked; render(); } });
        return h('div', { class: 'card' },
            h('details', { keep: 'pantry-clean-slate' },
                h('summary', null, h('b', null, 'Clean Slate'), h('span', { class: 't-plain' }, 'delete tags and captions to start over')),
                h('p', { class: 't-help', style: 'margin:12px 0' }, 'For testing: clears this folder\'s tags and captions, in the files and in what the app remembers, so the next run starts fresh. ',
                    h('b', null, 'Your hints are never deleted'), ': not an image\'s hint and not the dataset hint. Settings, jars, recipes and old tests in Taste Test stay too.'),
                h('div', { class: 'stack', style: 'margin-bottom:12px' },
                    row('tags', 'Tags', 'Every tag file (picture.txt), and the app\'s tag reviews with their tag notes.'),
                    row('captions', 'Captions', 'Every caption file (picture_nl.txt), and the captions the app holds from Candy Factory (Run).'),
                    row('sheets', 'Fact sheets', 'Step 1 of two-step captions. Unticked, they are reused as long as the image and its hints are the same.'),
                    row('readings', 'The three taggers\' readings', 'Hybrid B\'s scores for each image. Leave unticked unless you want the taggers to read the images again; that is the slow part, and the same image always gets the same scores.')),
                h('button', { class: 'danger', disabled: !picked().length, onclick: (e) => act(e.target, async () => {
                    const would = await api('/api/dataset/clear', 'POST', { parts: picked(), dry: true });
                    const lines = [would.tag_files ? `${plural(would.tag_files, 'tag file')}` : null, would.tag_reviews ? `${plural(would.tag_reviews, 'tag review')} in the app` : null,
                        would.caption_files ? `${plural(would.caption_files, 'caption file')}` : null, would.captions ? `${plural(would.captions, 'caption')} in the app` : null,
                        would.sheets ? `${plural(would.sheets, 'fact sheet')}` : null, would.readings ? `the taggers' readings of ${plural(would.readings, 'image')}` : null].filter(Boolean);
                    if (!lines.length) { toast('There is nothing of that kind to delete in this folder.'); return; }
                    if (!confirm(`Delete from this folder:\n\n- ${lines.join('\n- ')}\n\nHints are kept. Deleted files are first copied to CandyCaption's backup folder.`)) return;
                    const done = await api('/api/dataset/clear', 'POST', { parts: picked() });
                    toast(`Deleted. ${done.backup ? `The files are backed up in ${done.backup}` : 'No files were involved.'}`);
                    await reload();
                }) }, 'Delete what is ticked…')));
    }

    function render() {
        if (!App.dataset.open) { panel.replaceChildren(openBar()); return; }
        keepFocus(panel, () => panel.replaceChildren(openBar(), factsCard(), healthCard(), grid(), wipeCard()));
    }

    App.tabs.dataset = { show: () => act(null, async () => { if (App.dataset.open) await reload(); else render(); }), openFolder };
})();
