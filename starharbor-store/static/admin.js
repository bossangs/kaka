(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const state = { csrf: '', user: null, page: 'dashboard', categories: [] };
  const money = cents => `¥${(Number(cents || 0) / 100).toFixed(2)}`;
  const statusName = key => ({pending:'待处理',paid:'待发货',fulfilled:'已完成',expired:'已过期',cancelled:'已取消',approved:'已批准',rejected:'已拒绝',available:'可用',redeemed:'已兑换',revoked:'已禁用'}[key] || key || '—');
  const kindName = key => ({recharge:'人工充值',card_redeem:'卡密兑换',payment:'钱包支付',order_payment:'订单支付',refund:'退款'}[key] || key || '—');

  function toast(message) {
    const el = $('#toast');
    el.textContent = message;
    el.classList.add('show');
    window.setTimeout(() => el.classList.remove('show'), 2800);
  }

  async function api(url, options = {}) {
    const method = (options.method || 'GET').toUpperCase();
    const headers = { Accept: 'application/json', ...(options.headers || {}) };
    if (method !== 'GET') {
      headers['Content-Type'] = 'application/json';
      headers['X-CSRF-Token'] = state.csrf;
    }
    const response = await fetch(url, { credentials: 'same-origin', ...options, headers });
    const data = await response.json().catch(() => ({ ok: false, error: '服务返回异常' }));
    if (!response.ok || data.ok === false) { const details = data.errors && typeof data.errors === 'object' ? Object.entries(data.errors).map(([key, value]) => `${key}：${Array.isArray(value) ? value.join('、') : value}`).join('；') : ''; throw new Error(details || data.error || data.message || '请求失败'); }
    return data;
  }

  function table(headers, rows) {
    const tableEl = document.createElement('table');
    tableEl.className = 'table';
    const head = document.createElement('thead');
    const headRow = document.createElement('tr');
    headers.forEach(text => { const th = document.createElement('th'); th.textContent = text; headRow.append(th); });
    head.append(headRow);
    const body = document.createElement('tbody');
    rows.forEach(cells => {
      const row = document.createElement('tr');
      cells.forEach((cell, index) => { const td = document.createElement('td'); td.dataset.label = headers[index] || ''; if (cell instanceof Node) td.append(cell); else td.textContent = String(cell ?? ''); row.append(td); });
      body.append(row);
    });
    tableEl.append(head, body);
    const wrap = document.createElement('div'); wrap.className = 'table-wrap'; wrap.append(tableEl);
    return wrap;
  }

  function shell(title, eyebrow) {
    const app = $('#app');
    app.replaceChildren();
    const content = document.createElement('div'); content.className = 'content';
    const head = document.createElement('div'); head.className = 'content-head';
    const copy = document.createElement('div');
    const e = document.createElement('p'); e.className = 'eyebrow'; e.textContent = eyebrow || 'STARHARBOR OPS';
    const h = document.createElement('h1'); h.textContent = title;
    copy.append(e, h); head.append(copy); content.append(head); app.append(content);
    return content;
  }

  function actionButton(label, handler, className = 'ghost') {
    const button = document.createElement('button'); button.type = 'button'; button.className = className; button.textContent = label; button.onclick = handler; return button;
  }

  async function dashboard() {
    const content = shell('概览', 'CONTROL ROOM');
    const data = await api('/api/admin/dashboard');
    const stats = document.createElement('div'); stats.className = 'stats';
    [['总收入', money(data.stats.revenue_cents)], ['已支付订单', data.stats.paid_orders], ['待处理订单', data.stats.pending_orders], ['可用卡密', data.stats.available_cards]].forEach(([label, value]) => { const card = document.createElement('div'); card.className = 'stat'; const small = document.createElement('small'); small.textContent = label; const strong = document.createElement('strong'); strong.textContent = value; card.append(small, strong); stats.append(card); });
    content.append(stats);
    try { const up = await api('/api/admin/upstream/summary'); if (up.failed_jobs || up.site_errors) { const n = document.createElement('p'); n.className = 'notice bad'; n.textContent = [up.failed_jobs ? `${up.failed_jobs} 个上游采购任务待人工处理` : '', up.site_errors ? `${up.site_errors} 个上游站点同步异常` : ''].filter(Boolean).join('，') + '，请到「上游站点」核对。'; const go2 = actionButton('去处理', () => go('upstream')); go2.style.marginLeft = '8px'; n.append(go2); content.append(n); } } catch (_) {}
    const low = document.createElement('div'); low.className = 'panel'; const lowTitle = document.createElement('h2'); lowTitle.textContent = '低库存清单'; low.append(lowTitle);
    const lowItems = data.low_stock || [];
    low.append(lowItems.length ? table(['商品', '交付方式', '库存'], lowItems.map(p => [p.name, p.delivery_type === 'auto' ? '自动卡密' : '人工/上游', p.stock])) : Object.assign(document.createElement('p'), { textContent: '暂无低库存商品。' }));
    content.append(low);
    const recent = document.createElement('div'); recent.className = 'panel'; const title = document.createElement('h2'); title.textContent = '最近订单'; recent.append(title, !(data.recent_orders || []).length ? Object.assign(document.createElement('p'), { textContent: '暂无订单。' }) : table(['订单号', '邮箱', '状态', '金额', '创建时间'], (data.recent_orders || []).map(o => [o.order_no, o.email, statusName(o.status), money(o.total_cents), String(o.created_at || '').slice(0, 16).replace('T', ' ')]))); content.append(recent);
  }

  async function orders() {
    const content = shell('订单管理', 'ORDERS');
    const exportLink = document.createElement('a'); exportLink.className = 'button mint'; exportLink.href = '/api/admin/orders.csv'; exportLink.target = '_blank'; exportLink.textContent = '导出 CSV'; $('.content-head', content).append(exportLink);
    const panel = document.createElement('div'); panel.className = 'panel'; const filters = document.createElement('div'); filters.className = 'filters';
    const select = document.createElement('select'); ['', 'pending', 'paid', 'fulfilled', 'expired', 'cancelled'].forEach(value => { const option = document.createElement('option'); option.value = value; option.textContent = value || '全部状态'; select.append(option); });
    const filterButton = actionButton('筛选', load, 'button'); filters.append(select, filterButton); panel.append(filters); const body = document.createElement('div'); panel.append(body); content.append(panel);
    async function load() { const data = await api(`/api/admin/orders?status=${encodeURIComponent(select.value)}`); body.replaceChildren(table(['订单号', '来源网站', '邮箱', '状态', '金额', '创建时间', '操作'], (data.items || []).map(order => [order.order_no, order.source?.name || '商城前台', order.email, statusName(order.status), money(order.total_cents), order.created_at, actionButton('查看详情', () => showOrder(order))]))); }
    await load();
  }

  async function showOrder(summary) {
    const body = document.createElement('div'); const heading = document.createElement('h2'); heading.textContent = `订单 ${summary.order_no}`; body.append(heading);
    try {
      const data = await api(`/api/orders/${encodeURIComponent(summary.order_no)}`); const order = data.order || summary;
      const meta = document.createElement('p'); meta.textContent = `${order.email} · ${statusName(order.status)} · ${money(order.total_cents)} · 来源：${order.source?.name || '商城前台'}`; body.append(meta);
      const itemTitle = document.createElement('h3'); itemTitle.textContent = '商品明细'; body.append(itemTitle);
      body.append(table(['商品', '数量', '单价'], (order.items || []).map(item => [item.name, item.quantity, money(item.unit_cents)])));
      const deliveryTitle = document.createElement('h3'); deliveryTitle.textContent = '交付内容'; body.append(deliveryTitle);
      body.append(table(['商品', '交付方式', '内容'], (order.deliveries || []).map(item => [item.product_name, item.delivery_type, item.content])));
      const hasManual = (order.items || []).some(item => item.delivery_type === 'manual');
      if (order.status === 'paid' && hasManual) {
        const form = document.createElement('form'); form.className = 'form'; const label = document.createElement('label'); label.textContent = '手工发货内容'; const textarea = document.createElement('textarea'); textarea.required = true; textarea.placeholder = '填写剩余手工交付内容'; const submit = document.createElement('button'); submit.className = 'button'; submit.textContent = '确认发货'; form.append(label, textarea, submit); form.onsubmit = async event => { event.preventDefault(); try { await api(`/api/admin/orders/${encodeURIComponent(order.order_no)}/fulfill`, { method: 'POST', body: JSON.stringify({ content: textarea.value }) }); $('#modal').close(); toast('发货成功'); orders(); } catch (error) { toast(error.message); } }; body.append(form);
      }
    } catch (error) { const p = document.createElement('p'); p.textContent = error.message; body.append(p); }
    $('#modalBody').replaceChildren(body); $('#modal').showModal();
  }

  async function loadCategories() { const data = await api('/api/admin/categories'); state.categories = data.items || []; return state.categories; }

  async function products() {
    const content = shell('商品目录', 'CATALOG'); const add = document.createElement('button'); add.className = 'button mint'; add.textContent = '新增商品'; add.onclick = () => productForm(); $('.content-head', content).append(add);
    await loadCategories(); const data = await api('/api/admin/products'); const panel = document.createElement('div'); panel.className = 'panel'; const grid = document.createElement('div'); grid.className = 'grid-cards';
    (data.items || []).forEach(product => { const card = document.createElement('article'); card.className = 'item-card'; const h = document.createElement('h3'); h.textContent = product.name; const p = document.createElement('p'); p.textContent = `${money(product.price_cents)} · ${product.delivery_type === 'auto' ? '自动卡密' : (product.upstream_site ? '上游代发（前台显示自动发卡）' : '手工服务')} · 库存 ${product.stock} · ${product.active === false ? '已下架' : '在售'}`; if (product.upstream_site) { const src = document.createElement('span'); src.className = 'tag info'; src.textContent = '上游 · ' + product.upstream_site; h.append(' ', src); } if (product.image) { const img = document.createElement('img'); img.src = product.image; img.alt = ''; img.loading = 'lazy'; img.width = 64; img.height = 64; img.className = 'item-thumb'; card.append(img); } const actions = document.createElement('div'); actions.className = 'actions'; actions.append(actionButton('编辑', () => productForm(product))); if (product.delivery_type === 'auto') actions.append(actionButton('导入卡密', () => cardForm(product))); actions.append(actionButton(product.active === false ? '恢复上架' : '下架', () => toggleProduct(product))); const slugLine = document.createElement('p'); slugLine.className = 'slug'; slugLine.textContent = '/products/' + (product.slug || product.id); card.append(h, p, slugLine, actions); grid.append(card); }); panel.append(grid); content.append(panel);
  }

  function productForm(product = {}) {
    const form = document.createElement('form'); form.className = 'form'; const title = document.createElement('h2'); title.textContent = product.id ? '编辑商品' : '新增商品'; form.append(title); const fields = {};
    function field(name, labelText, type = 'text') { const label = document.createElement('label'); label.textContent = labelText; const input = document.createElement('input'); input.name = name; input.type = type; input.value = product[name] ?? ''; if (type === 'number') input.min = '0'; label.append(input); form.append(label); fields[name] = input; }
    field('name', '商品名称');
    const slugLabel = document.createElement('label'); slugLabel.textContent = '链接地址（slug）'; const slugBox = document.createElement('div'); slugBox.className = 'slug-field'; const prefix = document.createElement('span'); prefix.textContent = '/products/'; const slugInput = document.createElement('input'); slugInput.name = 'slug'; slugInput.value = product.slug || ''; slugInput.placeholder = '留空按名称自动生成'; slugInput.maxLength = 80; slugInput.pattern = '[a-z0-9]+(-[a-z0-9]+)*'; slugInput.autocapitalize = 'off'; slugInput.spellcheck = false; slugBox.append(prefix, slugInput); const slugHint = document.createElement('span'); slugHint.className = 'field-hint'; slugHint.textContent = '仅小写字母、数字和连字符；修改后旧链接自动 301 跳转到新地址。'; slugLabel.append(slugBox, slugHint); form.append(slugLabel); fields.slug = slugInput;
    const descLabel = document.createElement('label'); descLabel.textContent = '描述'; const desc = document.createElement('textarea'); desc.name = 'description'; desc.rows = 8; desc.value = product.description_source ?? product.description ?? ''; const descHelp = document.createElement('small'); descHelp.className = 'field-help'; descHelp.textContent = '支持纯文本（保留换行）或 HTML：段落、加粗、列表、标题、表格、链接、图片等；保存时自动清洗，远程图片会下载到本站（最多 20 张）。'; descLabel.append(desc, descHelp); form.append(descLabel); fields.description = desc;
    field('price_cents', '价格（分）', 'number');
    const deliveryLabel = document.createElement('label'); deliveryLabel.textContent = '交付方式'; const delivery = document.createElement('select'); delivery.name = 'delivery_type'; [['auto', '自动交付'], ['manual', '人工交付']].forEach(([value, text]) => { const option = document.createElement('option'); option.value = value; option.textContent = text; delivery.append(option); }); delivery.value = product.delivery_type || 'auto'; deliveryLabel.append(delivery); form.append(deliveryLabel); fields.delivery_type = delivery;
    const categoryLabel = document.createElement('label'); categoryLabel.textContent = '商品类别'; const category = document.createElement('select'); category.name = 'category_id'; const blank = document.createElement('option'); blank.value = ''; blank.textContent = '未分类'; category.append(blank); state.categories.forEach(item => { const option = document.createElement('option'); option.value = item.id; option.textContent = item.name; category.append(option); }); category.value = product.category_id || ''; categoryLabel.append(category); form.append(categoryLabel); fields.category_id = category;
    field('stock', '库存数量', 'number'); field('badge', '展示标签（可选，如热门、推荐）');
    const imageLabel = document.createElement('label'); imageLabel.textContent = '商品图片（jpg/png/webp/gif，≤5MB，建议正方形或 16:10）';
    const imageBox = document.createElement('div'); imageBox.className = 'image-field';
    const preview = document.createElement('img'); preview.className = 'image-preview'; preview.alt = ''; preview.width = 96; preview.height = 96; preview.hidden = !product.image; if (product.image) preview.src = product.image;
    const file = document.createElement('input'); file.type = 'file'; file.accept = 'image/jpeg,image/png,image/webp,image/gif';
    const url = document.createElement('input'); url.type = 'url'; url.placeholder = '或填写图片 URL（保存时下载到本站，不会外链）'; url.maxLength = 2048;
    const removeLabel = document.createElement('label'); removeLabel.className = 'check'; const remove = document.createElement('input'); remove.type = 'checkbox'; const removeText = document.createElement('span'); removeText.textContent = '删除当前图片'; removeLabel.append(remove, removeText); removeLabel.hidden = !product.image;
    file.onchange = () => { const f = file.files[0]; if (!f) return; if (f.size > 5 * 1024 * 1024) { toast('图片不能超过 5MB'); file.value = ''; return; } preview.src = URL.createObjectURL(f); preview.hidden = false; remove.checked = false; };
    imageBox.append(preview, file, url, removeLabel); imageLabel.append(imageBox); form.append(imageLabel);
    async function saveImage(id) {
      if (file.files[0]) {
        const response = await fetch(`/api/admin/products/${id}/image`, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': state.csrf, 'Content-Type': 'application/octet-stream', Accept: 'application/json' }, body: file.files[0] });
        const data = await response.json().catch(() => ({ ok: false, error: '图片上传失败' })); if (!response.ok || data.ok === false) throw new Error('商品已保存，但' + (data.error || '图片上传失败'));
      } else if (url.value.trim()) {
        try { await api(`/api/admin/products/${id}/image`, { method: 'POST', body: JSON.stringify({ url: url.value.trim() }) }); } catch (error) { throw new Error('商品已保存，但' + error.message); }
      } else if (remove.checked) await api(`/api/admin/products/${id}/image`, { method: 'DELETE', body: '{}' });
    }
    const activeLabel = document.createElement('label'); activeLabel.className = 'check'; const active = document.createElement('input'); active.type = 'checkbox'; active.name = 'active'; active.checked = product.active !== false; const activeText = document.createElement('span'); activeText.textContent = '商品上架（勾选后前台可购买）'; activeLabel.append(active, activeText); form.append(activeLabel); fields.active = active;
    const submit = document.createElement('button'); submit.className = 'button'; submit.textContent = '保存'; form.append(submit);
    form.onsubmit = async event => { event.preventDefault(); const payload = { name: fields.name.value, slug: fields.slug.value.trim(), description: fields.description.value, price_cents: Number(fields.price_cents.value || 0), delivery_type: fields.delivery_type.value, category_id: fields.category_id.value ? Number(fields.category_id.value) : null, stock: Number(fields.stock.value || 0), badge: fields.badge.value, active: fields.active.checked }; if (product.id && product.accent) payload.accent = product.accent; try { const saved = await api(product.id ? `/api/admin/products/${product.id}` : '/api/admin/products', { method: product.id ? 'PUT' : 'POST', body: JSON.stringify(payload) }); await saveImage(saved.product.id); $('#modal').close(); toast('商品已保存'); products(); } catch (error) { toast(error.message); if (!product.id) products(); } };
    $('#modalBody').replaceChildren(form); $('#modal').showModal();
  }

  async function toggleProduct(product) { try { if (product.active === false) await api(`/api/admin/products/${product.id}`, { method: 'PUT', body: JSON.stringify({ active: true }) }); else await api(`/api/admin/products/${product.id}`, { method: 'DELETE', body: '{}' }); toast(product.active === false ? '商品已恢复上架' : '商品已下架'); products(); } catch (error) { toast(error.message); } }

  function cardForm(product) { const form = document.createElement('form'); form.className = 'form'; const h = document.createElement('h2'); h.textContent = `导入卡密 · ${product.name}`; const textarea = document.createElement('textarea'); textarea.required = true; textarea.placeholder = '每行一条卡密'; const button = document.createElement('button'); button.className = 'button'; button.textContent = '导入'; form.append(h, textarea, button); form.onsubmit = async event => { event.preventDefault(); try { await api(`/api/admin/products/${product.id}/cards`, { method: 'POST', body: JSON.stringify({ codes: textarea.value.split(/\r?\n/).map(x => x.trim()).filter(Boolean) }) }); $('#modal').close(); toast('卡密导入成功'); } catch (error) { toast(error.message); } }; $('#modalBody').replaceChildren(form); $('#modal').showModal(); }

  async function categories() {
    const content = shell('分类管理', 'TAXONOMY'); const panel = document.createElement('div'); panel.className = 'panel';
    const note=document.createElement('p');note.className='notice';note.textContent='支持新增、编辑和删除分类。有商品引用的分类不能删除（包括已下架商品），请先调整商品分类。';panel.append(note);
    const form = document.createElement('form'); form.className = 'filters';
    function categoryField(form,caption,key,value=''){const label=document.createElement('label');label.textContent=caption;const input=document.createElement('input');input.name=key;input.value=value;input.required=key!=='slug';input.maxLength=80;if(key==='slug'){input.pattern='[a-z0-9]+(-[a-z0-9]+)*';input.placeholder='留空按名称自动生成，如 digital-tools';input.autocapitalize='off';}label.append(input);form.append(label);return input;}
    const name=categoryField(form,'分类名称','name');const slug=categoryField(form,'链接地址 /categories/…（可留空）','slug');const save = document.createElement('button'); save.className = 'button'; save.textContent = '新增分类'; form.append(save); panel.append(form); const list = document.createElement('div'); panel.append(list); content.append(panel);
    async function load() { const data = await api('/api/admin/categories'); list.replaceChildren(table(['ID', '名称', '链接地址', '操作'], (data.items || []).map(item => [item.id, item.name, item.slug, (() => { const wrap = document.createElement('div'); wrap.className = 'actions'; wrap.append(actionButton('编辑', () => editCategory(item)), actionButton('删除', () => deleteCategory(item), 'ghost danger')); return wrap; })()] ))); }
    form.onsubmit = async event => { event.preventDefault(); try { await api('/api/admin/categories', { method: 'POST', body: JSON.stringify({ name: name.value, slug: slug.value }) }); name.value = ''; slug.value = ''; await load(); } catch (error) { toast(error.message); } };
    function editCategory(item) { const edit = document.createElement('form'); edit.className = 'form'; const h = document.createElement('h2'); h.textContent = '编辑分类';edit.append(h);const n=categoryField(edit,'分类名称','name',item.name);const s=categoryField(edit,'链接地址 /categories/…（改后旧链接 301 跳转）','slug',item.slug);const b = document.createElement('button'); b.className = 'button'; b.textContent = '保存'; edit.append(b); edit.onsubmit = async event => { event.preventDefault(); try { await api(`/api/admin/categories/${item.id}`, { method: 'PUT', body: JSON.stringify({ name: n.value, slug: s.value }) }); $('#modal').close(); await load(); } catch (error) { toast(error.message); } }; $('#modalBody').replaceChildren(edit); $('#modal').showModal(); }
    async function deleteCategory(item) { if (!window.confirm(`删除分类“${item.name}”？`)) return; try { await api(`/api/admin/categories/${item.id}`, { method: 'DELETE', body: '{}' }); await load(); } catch (error) { toast(error.message); } }
    await load();
  }

  async function users() { const content = shell('用户列表', 'CUSTOMERS'); const panel = document.createElement('div'); panel.className = 'panel'; const data = await api('/api/admin/users'); panel.append(table(['ID', '邮箱', '角色', '注册时间'], (data.items || []).map(x => [x.id, x.email, x.role, x.created_at]))); content.append(panel); }

  async function renderPaymentSettings(container) {
    const data = await api('/api/admin/payment-settings');
    container.replaceChildren();
    (data.channels || []).forEach(channel => {
      const card = document.createElement('section'); card.className = 'payment-card';
      const head = document.createElement('div'); head.className = 'payment-card-head';
      const heading = document.createElement('h3'); heading.textContent = channel.name || channel.id;
      const status = document.createElement('span'); status.className = `tag ${channel.configured ? '' : 'warn'}`; status.textContent = channel.configured ? '配置完整' : '未配置完整';
      head.append(heading, status); card.append(head);
      const form = document.createElement('form'); form.className = 'form payment-form';
      const fieldEls = new Map();
      (channel.fields || []).forEach(field => {
        const label = document.createElement('label'); label.className = 'payment-field';
        const caption = document.createElement('span'); caption.className = 'field-label'; caption.textContent = `${field.label || field.key}${field.required ? ' · 必填' : ''}`; label.append(caption);
        let input;
        const isPem = field.type === 'textarea' || String(field.type || '').startsWith('pem') || /pem|private.?key|certificate|cert/i.test(field.key || '');
        if (field.type === 'multi' && Array.isArray(field.options)) { input = document.createElement('div'); input.className = 'checks'; const selected = String(field.value || '').split(',').filter(Boolean); field.options.forEach(([value, text]) => { const l = document.createElement('label'); const c = document.createElement('input'); c.type = 'checkbox'; c.value = value; c.checked = selected.includes(value); l.append(c, document.createTextNode(text)); input.append(l); }); Object.defineProperty(input, 'value', { get: () => [...input.querySelectorAll('input:checked')].map(c => c.value).join(','), set: () => {}, configurable: true }); }
        else if (field.type === 'choice' && Array.isArray(field.options)) { input = document.createElement('select'); field.options.forEach(([value, text]) => { const option = document.createElement('option'); option.value = value; option.textContent = text; input.append(option); }); }
        else if (field.type === 'boolean') { input = document.createElement('select'); [['false', '关闭（正式环境）'], ['true', '开启（沙盒环境）']].forEach(([value, text]) => { const option = document.createElement('option'); option.value = value; option.textContent = text; input.append(option); }); input.value = 'false'; }
        else if (isPem) { input = document.createElement('textarea'); input.rows = 5; input.spellcheck = false; input.placeholder = field.secret && field.configured ? '已保存，留空表示保留原值' : (field.help || ''); }
        else { input = document.createElement('input'); input.type = field.secret ? 'password' : (['number', 'rate'].includes(field.type) ? 'number' : 'text'); input.placeholder = field.secret && field.configured ? '已保存，留空表示保留原值' : (field.default ? '留空即使用官方默认地址' : (field.placeholder ? `例如 ${field.placeholder}` : (field.help || ''))); if (field.type === 'url' || field.type === 'epay_url') { input.type = 'url'; input.inputMode = 'url'; } }
        if (input.tagName !== 'DIV') { input.name = field.key; input.autocomplete = field.secret ? 'new-password' : 'off'; }
        if (!field.secret && field.value != null && field.type !== 'multi') input.value = field.type === 'boolean' ? (field.value || 'false') : (field.value || (field.type === 'choice' && field.options ? field.options[0][0] : ''));
        if (input.type === 'number') input.step = 'any';
        // Disabled channels may save incomplete drafts; the server enforces completeness on enable.
        input.required = false;
        label.append(input);
        if (field.help) { const help = document.createElement('small'); help.className = 'field-help'; help.textContent = field.help; label.append(help); }
        if (field.default) { const eff = document.createElement('small'); eff.className = 'field-help effective'; eff.textContent = field.value ? `当前使用自定义地址：${field.value}` : `当前使用官方默认：${field.default}`; label.append(eff); }
        const clear = document.createElement('label'); clear.className = 'check clear-secret';
        if (field.secret) { const checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.name = `clear_${field.key}`; checkbox.disabled = !field.configured; const clearText = document.createElement('span'); clearText.textContent = '清除已保存秘密'; clear.append(checkbox, clearText); label.append(clear); checkbox.addEventListener('change', () => { input.disabled = checkbox.checked; if (checkbox.checked) input.value = ''; }); fieldEls.set(field.key, { field, input, checkbox }); } else fieldEls.set(field.key, { field, input, checkbox: null });
        form.append(label);
      });
      if ((channel.callbacks || []).length) {
        const box = document.createElement('div'); box.className = 'callback-box';
        const cap = document.createElement('span'); cap.className = 'field-label'; cap.textContent = '回调 / 通知地址（按站点地址自动生成，无需填写）'; box.append(cap);
        if (data.callback_warning) { const w = document.createElement('small'); w.className = 'field-help warn'; w.textContent = data.callback_warning; box.append(w); }
        channel.callbacks.forEach(cb => {
          const row = document.createElement('div'); row.className = 'callback-row';
          const name = document.createElement('small'); name.className = 'callback-label'; name.textContent = cb.label;
          const line = document.createElement('div'); line.className = 'callback-line';
          const out = document.createElement('code'); out.className = 'callback-url'; out.textContent = cb.url; out.tabIndex = 0; out.setAttribute('aria-label', cb.label);
          const copy = document.createElement('button'); copy.type = 'button'; copy.className = 'button ghost copy-btn'; copy.textContent = '复制';
          copy.onclick = async () => { try { await navigator.clipboard.writeText(cb.url); toast('已复制：' + cb.label); } catch (_) { const r = document.createRange(); r.selectNodeContents(out); const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); toast('已选中地址，请长按复制'); } };
          line.append(out, copy); row.append(name, line);
          if (cb.help) { const h = document.createElement('small'); h.className = 'field-help'; h.textContent = cb.help; row.append(h); }
          box.append(row);
        });
        form.append(box);
      }
      const enabledLabel = document.createElement('label'); enabledLabel.className = 'check payment-enabled'; const enabled = document.createElement('input'); enabled.type = 'checkbox'; enabled.checked = channel.enabled === true; const enabledText = document.createElement('span'); enabledText.textContent = '启用此支付渠道'; enabledLabel.append(enabled, enabledText); form.append(enabledLabel);
      const feedback = document.createElement('div'); feedback.className = 'form-error'; feedback.hidden = true;
      const save = document.createElement('button'); save.type = 'submit'; save.className = 'button'; save.textContent = '保存渠道设置'; form.append(feedback, save);
      form.onsubmit = async event => { event.preventDefault(); if (save.disabled) return; save.disabled = true; feedback.hidden = true; feedback.textContent = '';
        const values = {}; const clear_secrets = [];
        (channel.fields || []).forEach(field => { const item = fieldEls.get(field.key); if (!item) return; if (field.secret) { if (item.checkbox.checked) clear_secrets.push(field.key); else if (item.input.value !== '') values[field.key] = item.input.value; } else values[field.key] = item.input.value; });
        try { const result = await api(`/api/admin/payment-settings/${encodeURIComponent(channel.id)}`, { method: 'PUT', body: JSON.stringify({ enabled: enabled.checked, values, clear_secrets }) });
          fieldEls.forEach(item => { item.input.value = ''; if (item.checkbox) { item.checkbox.checked = false; item.input.disabled = false; } });
          save.disabled = false; toast(result.message || '支付渠道设置已保存'); await renderPaymentSettings(container);
        } catch (error) { save.disabled = false; feedback.hidden = false; feedback.textContent = error.message; }
      };
      card.append(form); container.append(card);
    });
    if (!(data.channels || []).length) { const empty = document.createElement('p'); empty.textContent = '暂无可配置的支付渠道。'; container.append(empty); }
  }

  async function renderNotificationSettings(container) {
    const data = await api('/api/admin/notification-settings');
    container.replaceChildren();
    const groups = data.groups || [];
    groups.forEach(group => {
      const card = document.createElement('section'); card.className = 'payment-card notification-card';
      const head = document.createElement('div'); head.className = 'payment-card-head';
      const heading = document.createElement('h3'); heading.textContent = group.name || group.id;
      const status = document.createElement('span'); status.className = `tag ${group.configured ? '' : 'warn'}`; status.textContent = group.configured ? '配置完整' : (group.missing?.length ? `缺少 ${group.missing.length} 项` : '未配置完整');
      head.append(heading, status); card.append(head);
      const form = document.createElement('form'); form.className = 'form payment-form notification-form';
      const fieldEls = new Map();
      (group.fields || []).forEach(field => {
        const label = document.createElement('label'); label.className = 'payment-field';
        const caption = document.createElement('span'); caption.className = 'field-label'; caption.textContent = `${field.label || field.key}${field.required ? ' · 必填' : ''}`; label.append(caption);
        let input;
        const type = String(field.type || 'string').toLowerCase();
        if (type === 'boolean') {
          input = document.createElement('select');
          [['false', '关闭'], ['true', '开启']].forEach(([value, text]) => { const option = document.createElement('option'); option.value = value; option.textContent = text; input.append(option); });
          input.value = String(field.value ?? 'false').toLowerCase() === 'true' ? 'true' : 'false';
        } else if (type === 'enum' || field.key === 'SMTP_SECURITY') {
          input = document.createElement('select');
          const options = field.key === 'SMTP_SECURITY' ? [['starttls', 'STARTTLS'], ['ssl', 'SSL']] : (field.options || field.values || []).map(option => Array.isArray(option) ? option : [option.key ?? option.value, option.label ?? option.name ?? option.key ?? option.value]);
          options.forEach(([value, text]) => { if (value == null) return; const option = document.createElement('option'); option.value = String(value); option.textContent = String(text ?? value); input.append(option); });
          if (field.value) input.value = String(field.value);
        } else {
          input = document.createElement('input'); input.type = field.secret ? 'password' : (['number','port','timeout'].includes(type) ? 'number' : (type === 'email' ? 'email' : 'text'));
          if (!field.secret && field.value != null) input.value = String(field.value);
          if (input.type === 'number') input.step = 'any';
        }
        if (input.tagName !== 'DIV') { input.name = field.key; input.autocomplete = field.secret ? 'new-password' : 'off'; } input.required = false;
        if (field.secret) input.placeholder = field.configured ? '已保存，留空表示保留原值' : (field.help || '');
        else if (field.help && !input.value) input.placeholder = field.help;
        label.append(input);
        if (field.help) { const help = document.createElement('small'); help.className = 'field-help'; help.textContent = field.help; label.append(help); }
        let checkbox = null;
        if (field.secret) {
          const clear = document.createElement('label'); clear.className = 'check clear-secret'; checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.name = `clear_${field.key}`; checkbox.disabled = !field.configured; const clearText = document.createElement('span'); clearText.textContent = '清除已保存秘密'; clear.append(checkbox, clearText); label.append(clear);
          checkbox.addEventListener('change', () => { input.disabled = checkbox.checked; if (checkbox.checked) input.value = ''; });
        }
        fieldEls.set(field.key, { field, input, checkbox }); form.append(label);
      });
      const enabledLabel = document.createElement('label'); enabledLabel.className = 'check payment-enabled'; const enabled = document.createElement('input'); enabled.type = 'checkbox'; enabled.checked = group.enabled === true; const enabledText = document.createElement('span'); enabledText.textContent = '启用此通知组'; enabledLabel.append(enabled, enabledText); form.append(enabledLabel);
      const feedback = document.createElement('div'); feedback.className = 'form-error'; feedback.hidden = true;
      const save = document.createElement('button'); save.type = 'submit'; save.className = 'button'; save.textContent = '保存通知设置'; form.append(feedback, save);
      form.onsubmit = async event => { event.preventDefault(); if (save.disabled) return; save.disabled = true; feedback.hidden = true; feedback.textContent = ''; const values = {}; const clear_secrets = [];
        (group.fields || []).forEach(field => { const item = fieldEls.get(field.key); if (!item) return; if (field.secret) { if (item.checkbox?.checked) clear_secrets.push(field.key); else if (item.input.value !== '') values[field.key] = item.input.value; } else values[field.key] = String(item.input.value ?? ''); });
        try { const result = await api(`/api/admin/notification-settings/${encodeURIComponent(group.id)}`, { method: 'PUT', body: JSON.stringify({ enabled: enabled.checked, values, clear_secrets }) }); toast(result.message || '通知设置已保存'); await renderNotificationSettings(container); }
        catch (error) { save.disabled = false; feedback.hidden = false; feedback.textContent = error.message; }
      };
      card.append(form); container.append(card);
    });
    if (!groups.length) { const empty = document.createElement('p'); empty.textContent = '暂无可配置的通知组。'; container.append(empty); }
  }

  async function settings() {
    const content = shell('设置与密钥', 'CONFIGURATION'); const data = await api('/api/admin/settings'); const panel = document.createElement('div'); panel.className = 'panel'; const title = document.createElement('h2'); title.textContent = '商店信息'; const form = document.createElement('form'); form.className = 'form'; const name = document.createElement('input'); name.name = 'name'; name.value = data.shop?.name || ''; const tagline = document.createElement('input'); tagline.name = 'tagline'; tagline.value = data.shop?.tagline || ''; const button = document.createElement('button'); button.className = 'button'; button.textContent = '保存商店信息'; form.append(name, tagline, button); form.onsubmit = async event => { event.preventDefault(); try { await api('/api/admin/settings', { method: 'PUT', body: JSON.stringify({ name: name.value, tagline: tagline.value }) }); toast('设置已保存'); } catch (error) { toast(error.message); } }; panel.append(title, form);
    const paymentTitle = document.createElement('h2'); paymentTitle.textContent = '支付渠道管理'; panel.append(paymentTitle);
    const paymentIntro = document.createElement('p'); paymentIntro.className = 'notice'; paymentIntro.textContent = '后台保存立即生效，无需修改 .env 或重启。支付宝、微信支付、PayPal 的官方接口地址已内置（正式/沙箱按开关自动切换），只需填写商户资料；所有回调与通知地址按站点地址自动生成，复制到支付平台即可。易支付、BEpusdt 各家地址不同，需要填写网关地址。未配置完整的渠道不能启用。'; panel.append(paymentIntro);
    const paymentList = document.createElement('div'); paymentList.className = 'payment-list'; panel.append(paymentList);
    try { await renderPaymentSettings(paymentList); } catch (error) { const errorBox = document.createElement('p'); errorBox.className = 'form-error'; errorBox.textContent = `支付配置加载失败：${error.message}`; paymentList.append(errorBox); }
    const notificationTitle = document.createElement('h2'); notificationTitle.textContent = '邮件与 Telegram 通知';
    const notificationHelp = document.createElement('p'); notificationHelp.className = 'notice'; notificationHelp.textContent = '保存与校验不会发送真实邮件或 Telegram 消息；本页没有测试发送按钮。所有通知组和事件开关默认关闭，事件开关彼此独立。秘密字段留空会保留已保存值，勾选清除后才会删除。';
    const notificationList = document.createElement('div'); notificationList.className = 'payment-list notification-list'; panel.append(notificationTitle, notificationHelp, notificationList);
    try { await renderNotificationSettings(notificationList); } catch (error) { const errorBox = document.createElement('p'); errorBox.className = 'form-error'; errorBox.textContent = `通知配置加载失败：${error.message}`; notificationList.append(errorBox); }
    panel.append(actionButton('查看全部通知记录', showNotificationLog, 'button mint'));
    const mailTitle = document.createElement('h2'); mailTitle.textContent = '旧版发货邮件记录（只读）';
    const mailInfo = document.createElement('p'); mailInfo.textContent = `${data.mail?.enabled ? '已启用' : '未启用'} · ${data.mail?.configured ? 'SMTP配置完整' : 'SMTP未配置或不合法'} · ${data.mail?.include_delivery ? '包含交付内容' : '仅通知，买家凭原密码查单'}`;
    const mailHelp = document.createElement('p'); mailHelp.className = 'notice'; mailHelp.textContent = '这里只保留旧版历史记录，不补发旧任务。新的邮件与 Telegram 任务请查看上方全部通知记录；通知失败不撤销订单或发货。';
    panel.append(mailTitle, mailInfo, mailHelp, actionButton('查看旧版邮件记录', showDeliveryEmails, 'button mint'));
    const keyTitle = document.createElement('h2'); keyTitle.textContent = 'API Keys'; panel.append(keyTitle); const keys = await api('/api/admin/api-keys'); panel.append(table(['名称', '前缀', '状态', '创建时间', '操作'], (keys.items || []).map(key => [key.name, key.prefix, key.active ? 'active' : 'revoked', key.created_at, key.active ? actionButton('撤销', async () => { try { await api(`/api/admin/api-keys/${key.id}`, { method: 'DELETE', body: '{}' }); toast('密钥已撤销'); settings(); } catch (error) { toast(error.message); } }, 'ghost danger') : '—'])));
    const keyForm = document.createElement('form'); keyForm.className = 'filters'; const input = document.createElement('input'); input.required = true; input.placeholder = '新 Key 名称'; const create = document.createElement('button'); create.className = 'button'; create.textContent = '生成密钥'; keyForm.append(input, create); keyForm.onsubmit = async event => { event.preventDefault(); try { const result = await api('/api/admin/api-keys', { method: 'POST', body: JSON.stringify({ name: input.value }) }); const output = document.createElement('div'); output.className = 'key-once'; output.textContent = `API Key（仅此显示）：${result.api_key}\nAPI Secret（仅此显示）：${result.api_secret}`; panel.append(output); input.value = ''; toast('请立即保存密钥'); } catch (error) { toast(error.message); } }; panel.append(keyForm); content.append(panel);
  }

  async function showNotificationLog() {
    const box=document.createElement('div'); const heading=document.createElement('h2'); heading.textContent='邮件与 Telegram 通知记录';
    const note=document.createElement('p'); note.className='notice'; note.textContent='仅显示事件、状态和错误类别，不显示密钥或消息内容。关闭后未发送任务暂缓；重新开启会继续发送，最多尝试6次。SMTP接受或Telegram API成功不代表用户已阅读。';
    const list=document.createElement('div');
    async function load(){const data=await api('/api/admin/notifications');list.replaceChildren();list.append((data.items||[]).length?table(['订单号','渠道','事件','状态','尝试次数','错误类别','操作'],data.items.map(item=>[item.order_no||'—',item.channel,item.event_key,item.status,item.attempts,item.last_error||'—',item.status==='failed'?actionButton('重试通知',async()=>{try{await api(`/api/admin/notifications/${item.id}/retry`,{method:'POST',body:'{}'});toast('已重新入队，不会重复发货');await load();}catch(error){toast(error.message);}}):'—'])):Object.assign(document.createElement('p'),{textContent:'暂无通知任务。开关关闭时不会补发历史事件。'}));}
    box.append(heading,note,actionButton('刷新记录',()=>load().catch(error=>toast(error.message))),list);$('#modalBody').replaceChildren(box);$('#modal').showModal();try{await load();}catch(error){toast(error.message);}
  }

  async function showDeliveryEmails() {
    const box = document.createElement('div'); const heading = document.createElement('h2'); heading.textContent = '旧版发货邮件记录（只读）';
    const info = document.createElement('p'); info.className = 'notice'; const list = document.createElement('div');
    const states = {pending:'等待发送',sending:'发送中',sent:'SMTP已接受',failed:'最终失败'};
    async function load() {
      const data = await api('/api/admin/delivery-emails');
      info.textContent = `待发 ${data.counts.pending || 0} · 发送中 ${data.counts.sending || 0} · SMTP已接受 ${data.counts.sent || 0} · 失败 ${data.counts.failed || 0}。最近200条，每条实际交付对应一条通知。`;
      list.replaceChildren((data.items || []).length ? table(['订单号','商品','买家邮箱','状态','尝试次数','错误类别','操作'],data.items.map(item=>{
        let action = '—';
        if(item.status==='failed') action='历史任务，不再补发';
        return [item.order_no,item.product_name,item.email,states[item.status] || item.status,item.attempts,item.last_error || '—',action];
      })) : Object.assign(document.createElement('p'),{textContent:'暂无邮件任务。启用后，仅新的实际发货入队，不自动补发历史订单。'}));
    }
    box.append(heading,info,actionButton('刷新记录',()=>load().catch(error=>toast(error.message))),list);
    $('#modalBody').replaceChildren(box); $('#modal').showModal();
    try{await load();}catch(error){toast(error.message);}
  }

  async function wallet() {
    const content = shell('余额充值', 'WALLET OPERATIONS');
    const data = await api('/api/admin/wallet');
    const intro=document.createElement('p'); intro.className='notice'; intro.textContent='充值申请只有在人工核对并明确确认款项已到账后才能批准；批准操作需要二次确认。卡密只在生成成功时显示一次，请安全保存。'; content.append(intro);
    const makeForm=document.createElement('form'); makeForm.className='form wallet-admin-form'; const amount=document.createElement('input'); amount.type='number';amount.min='1';amount.required=true;amount.placeholder='卡密面额（分）'; const count=document.createElement('input');count.type='number';count.min='1';count.max='500';count.value='1';count.required=true;count.placeholder='生成数量'; const label=document.createElement('input');label.placeholder='标签（可选）'; const expires=document.createElement('input');expires.type='datetime-local'; const go=document.createElement('button');go.className='button';go.textContent='生成卡密'; makeForm.append(amount,count,label,expires,go); const output=document.createElement('div'); makeForm.onsubmit=async e=>{e.preventDefault();if(go.disabled)return;go.disabled=true;try{const d=await api('/api/admin/wallet/cards',{method:'POST',body:JSON.stringify({amount_cents:Number(amount.value),count:Number(count.value),label:label.value,expires_at:expires.value?new Date(expires.value).toISOString():null})}); const codes=(d.codes||[]).join('\n'); output.className='key-once';output.textContent=`卡密仅显示这一次，请立即复制或下载并安全保存，关闭页面后无法找回。\n${codes}`; const copy=actionButton('复制卡密',async()=>{await navigator.clipboard.writeText(codes);toast('已复制，请妥善保存');},'button mint'); const down=actionButton('下载卡密',()=>{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([codes],{type:'text/plain'}));a.download='wallet-codes.txt';a.click();URL.revokeObjectURL(a.href);},'button mint'); output.append(document.createElement('br'),copy,down);toast('卡密已生成，仅本次显示');const latest=await api('/api/admin/wallet');renderCards(latest.cards||[]);}catch(x){toast(x.message);}finally{go.disabled=false;}}; content.append(panelTitle('生成余额卡密'),makeForm,output);
    const usersPanel=document.createElement('div');usersPanel.className='panel';usersPanel.append(panelTitle('余额用户'));usersPanel.append(table(['ID','邮箱','余额'],(data.users||[]).map(x=>[x.id,x.email,money(x.balance_cents)])));content.append(usersPanel);
    const reqPanel=document.createElement('div');reqPanel.className='panel';reqPanel.append(panelTitle('充值申请审核'));reqPanel.append(table(['申请号','邮箱','金额','状态','时间','操作'],(data.recharges||[]).map(x=>{let act='—';if(x.status==='pending'){const wrap=document.createElement('div');wrap.className='actions';wrap.append(actionButton('批准',()=>approveRecharge(x),'button'),actionButton('拒绝',()=>rejectRecharge(x),'ghost danger'));act=wrap;}return [x.recharge_no||x.id,x.email,money(x.amount_cents),statusName(x.status),x.created_at,act];})));content.append(reqPanel);
    const cardPanel=document.createElement('div');cardPanel.className='panel';function renderCards(cards){cardPanel.replaceChildren(panelTitle('卡密列表'));cardPanel.append(table(['ID','批次','标签','面额','状态','到期','兑换人','操作'],cards.map(x=>[x.id,x.batch_no,x.label||'—',money(x.amount_cents),statusName(x.status),x.expires_at||'—',x.redeemed_by||'—',x.status==='available'?actionButton('禁用',async()=>{if(!confirm('确认禁用此卡密？'))return;try{await api(`/api/admin/wallet/cards/${x.id}/revoke`,{method:'POST',body:'{}'});toast('卡密已禁用');const latest=await api('/api/admin/wallet');renderCards(latest.cards||[]);}catch(e){toast(e.message);}}):'—'])));}renderCards(data.cards||[]);content.append(cardPanel);
    const ledgerPanel=document.createElement('div');ledgerPanel.className='panel';ledgerPanel.append(panelTitle('余额账本'));ledgerPanel.append(table(['邮箱','类型','变动','余额后','引用','时间'],(data.ledger||[]).map(x=>[x.email,kindName(x.kind),money(x.amount_cents),money(x.balance_after_cents),x.reference||'—',x.created_at])));content.append(ledgerPanel);
    function panelTitle(t){const h=document.createElement('h2');h.textContent=t;return h;}
    async function approveRecharge(x){const note=prompt('核款备注（可选）','');if(note===null)return;if(!confirm('请确认已核对并确认款项已到账，再批准此申请。确定继续？'))return;try{await api(`/api/admin/wallet/recharges/${x.id}/approve`,{method:'POST',body:JSON.stringify({note,confirmed:true})});toast('充值申请已批准');wallet();}catch(e){toast(`批准失败：${e.message}`);}}
    async function rejectRecharge(x){const note=prompt('拒绝原因（可选）','');if(note===null)return;if(!confirm('确定拒绝此充值申请？'))return;try{await api(`/api/admin/wallet/recharges/${x.id}/reject`,{method:'POST',body:JSON.stringify({note})});toast('申请已拒绝');wallet();}catch(e){toast(`拒绝失败：${e.message}`);}}
  }

  const pages = { dashboard, orders, products, categories, settings, users, wallet };
  const titles = { dashboard: '概览 Overview', orders: '订单 Orders', products: '商品 Products', categories: '分类 Categories', settings: '设置 Settings', users: '用户 Users', wallet: '余额充值 Wallet', upstream: '上游站点 Supply', resellers: '对接商户 Resellers', system: '系统管理 / 搬家', security: '安全防护 Security' };
  window.StarharborAdmin = { api, shell, table, toast, actionButton, money, statusName, state, go: page => go(page) };
  function closeSide() { $('.side').classList.remove('open'); $('#sideScrim')?.classList.remove('show'); }
  async function go(page) { const fn = pages[page] || (window.StarharborAdminPages || {})[page]; if (!fn) page = 'dashboard'; state.page = page; closeSide(); if (location.hash.slice(1) !== page) history.replaceState(null, '', '#' + page); window.scrollTo(0, 0); $('#pageTitle').textContent = titles[page] || page; $$('.nav').forEach(button => button.classList.toggle('active', button.dataset.page === page)); try { await (pages[page] || window.StarharborAdminPages[page])(); } catch (error) { toast(error.message); } }

  function showLogin() {
    const app = $('#app'); app.replaceChildren(); const box = document.createElement('div'); box.className = 'content'; const panel = document.createElement('div'); panel.className = 'panel'; const eyebrow = document.createElement('p'); eyebrow.className = 'eyebrow'; eyebrow.textContent = 'STARHARBOR OPS'; const heading = document.createElement('h1'); heading.textContent = '管理员登录'; const intro = document.createElement('p'); intro.textContent = '使用后台管理员邮箱和密码进入控制台。'; const form = document.createElement('form'); form.className = 'form'; const email = document.createElement('input'); email.type = 'email'; email.required = true; email.placeholder = '管理员邮箱'; const password = document.createElement('input'); password.type = 'password'; password.required = true; password.placeholder = '密码'; const button = document.createElement('button'); button.className = 'button'; button.textContent = '登录控制台'; form.append(email, password, button); form.onsubmit = async event => { event.preventDefault(); try { const result = await api('/api/auth/login', { method: 'POST', body: JSON.stringify({ email: email.value, password: password.value }) }); state.user = result.user; if (state.user?.role !== 'admin') throw new Error('该账号没有管理员权限'); $('#adminEmail').textContent = state.user.email; toast('登录成功'); addUsersNav(); const hash=location.hash.replace(/^#/, ''); const initial=Object.keys(titles).includes(hash)?hash:'dashboard'; go(initial); } catch (error) { toast(error.message); } }; panel.append(eyebrow, heading, intro, form); box.append(panel); app.append(box); }

  function addUsersNav() { if (!$('.nav[data-page="users"]')) { const button = document.createElement('button'); button.className = 'nav'; button.dataset.page = 'users'; button.textContent = '用户 Users'; button.onclick = () => go('users'); ($('.nav[data-page="settings"]') || $('.side-label')).insertAdjacentElement('beforebegin', button); } }

  $$('.nav[data-page]').forEach(button => button.onclick = () => go(button.dataset.page));
  window.addEventListener('hashchange', () => { const h = location.hash.slice(1); if (state.user?.role === 'admin' && h && h !== state.page && titles[h]) go(h); });
  $('[data-close]').onclick = () => $('#modal').close(); $('#mobileMenu').onclick = () => { const open = $('.side').classList.toggle('open'); $('#sideScrim').classList.toggle('show', open); }; $('#sideScrim').onclick = closeSide;
  $('#logout').onclick = async () => { try { await api('/api/auth/logout', { method: 'POST', body: '{}' }); const boot = await api('/api/bootstrap'); state.csrf = boot.csrf_token; state.user = null; $('#adminEmail').textContent=''; showLogin(); } catch (error) { toast(error.message); } };

  (async () => {
    try {
      const boot = await api('/api/bootstrap'); state.csrf = boot.csrf_token || ''; state.user = boot.user; $('#adminEmail').textContent = state.user?.email || '';
      if (!state.user) { showLogin(); return; }
      if (state.user.role !== 'admin') { showLogin(); toast('需要管理员权限'); return; }
      addUsersNav(); const hash=location.hash.replace(/^#/, ''); const initial=Object.keys(titles).includes(hash)?hash:'dashboard'; go(initial);
    } catch (error) { showLogin(); toast(error.message); }
  })();
})();
