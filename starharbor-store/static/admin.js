(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const state = { csrf: '', user: null, page: 'dashboard', categories: [] };
  const money = cents => `¥${(Number(cents || 0) / 100).toFixed(2)}`;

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
    if (!response.ok || data.ok === false) throw new Error(data.error || '请求失败');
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
      cells.forEach(cell => { const td = document.createElement('td'); if (cell instanceof Node) td.append(cell); else td.textContent = String(cell ?? ''); row.append(td); });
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
    const low = document.createElement('div'); low.className = 'panel'; const lowTitle = document.createElement('h2'); lowTitle.textContent = '低库存清单'; low.append(lowTitle);
    const lowItems = data.low_stock || [];
    low.append(lowItems.length ? table(['商品', '交付方式', '库存'], lowItems.map(p => [p.name, p.delivery_type, p.stock])) : Object.assign(document.createElement('p'), { textContent: '暂无低库存商品。' }));
    content.append(low);
    const recent = document.createElement('div'); recent.className = 'panel'; const title = document.createElement('h2'); title.textContent = '最近订单'; recent.append(title, table(['订单号', '邮箱', '状态', '金额', '创建时间'], (data.recent_orders || []).map(o => [o.order_no, o.email, o.status, money(o.total_cents), o.created_at]))); content.append(recent);
  }

  async function orders() {
    const content = shell('订单管理', 'ORDERS');
    const exportLink = document.createElement('a'); exportLink.className = 'button mint'; exportLink.href = '/api/admin/orders.csv'; exportLink.target = '_blank'; exportLink.textContent = '导出 CSV'; $('.content-head', content).append(exportLink);
    const panel = document.createElement('div'); panel.className = 'panel'; const filters = document.createElement('div'); filters.className = 'filters';
    const select = document.createElement('select'); ['', 'pending', 'paid', 'fulfilled', 'expired', 'cancelled'].forEach(value => { const option = document.createElement('option'); option.value = value; option.textContent = value || '全部状态'; select.append(option); });
    const filterButton = actionButton('筛选', load, 'button'); filters.append(select, filterButton); panel.append(filters); const body = document.createElement('div'); panel.append(body); content.append(panel);
    async function load() { const data = await api(`/api/admin/orders?status=${encodeURIComponent(select.value)}`); body.replaceChildren(table(['订单号', '来源网站', '邮箱', '状态', '金额', '创建时间', '操作'], (data.items || []).map(order => [order.order_no, order.source?.name || '商城前台', order.email, order.status, money(order.total_cents), order.created_at, actionButton('查看详情', () => showOrder(order))]))); }
    await load();
  }

  async function showOrder(summary) {
    const body = document.createElement('div'); const heading = document.createElement('h2'); heading.textContent = `订单 ${summary.order_no}`; body.append(heading);
    try {
      const data = await api(`/api/orders/${encodeURIComponent(summary.order_no)}`); const order = data.order || summary;
      const meta = document.createElement('p'); meta.textContent = `${order.email} · ${order.status} · ${money(order.total_cents)} · 来源：${order.source?.name || '商城前台'}`; body.append(meta);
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
    (data.items || []).forEach(product => { const card = document.createElement('article'); card.className = 'item-card'; const h = document.createElement('h3'); h.textContent = product.name; const p = document.createElement('p'); p.textContent = `${money(product.price_cents)} · ${product.delivery_type === 'auto' ? '自动卡密' : '手工服务'} · 库存 ${product.stock} · ${product.active === false ? '已下架' : '在售'}`; const actions = document.createElement('div'); actions.className = 'actions'; actions.append(actionButton('编辑', () => productForm(product))); if (product.delivery_type === 'auto') actions.append(actionButton('导入卡密', () => cardForm(product))); actions.append(actionButton(product.active === false ? '恢复上架' : '下架', () => toggleProduct(product))); card.append(h, p, actions); grid.append(card); }); panel.append(grid); content.append(panel);
  }

  function productForm(product = {}) {
    const form = document.createElement('form'); form.className = 'form'; const title = document.createElement('h2'); title.textContent = product.id ? '编辑商品' : '新增商品'; form.append(title); const fields = {};
    function field(name, labelText, type = 'text') { const label = document.createElement('label'); label.textContent = labelText; const input = document.createElement('input'); input.name = name; input.type = type; input.value = product[name] ?? ''; if (type === 'number') input.min = '0'; label.append(input); form.append(label); fields[name] = input; }
    field('name', '商品名称'); field('description', '描述'); field('price_cents', '价格（分）', 'number');
    const deliveryLabel = document.createElement('label'); deliveryLabel.textContent = '交付方式'; const delivery = document.createElement('select'); delivery.name = 'delivery_type'; [['auto', '自动交付'], ['manual', '人工交付']].forEach(([value, text]) => { const option = document.createElement('option'); option.value = value; option.textContent = text; delivery.append(option); }); delivery.value = product.delivery_type || 'auto'; deliveryLabel.append(delivery); form.append(deliveryLabel); fields.delivery_type = delivery;
    const categoryLabel = document.createElement('label'); categoryLabel.textContent = '商品类别'; const category = document.createElement('select'); category.name = 'category_id'; const blank = document.createElement('option'); blank.value = ''; blank.textContent = '未分类'; category.append(blank); state.categories.forEach(item => { const option = document.createElement('option'); option.value = item.id; option.textContent = item.name; category.append(option); }); category.value = product.category_id || ''; categoryLabel.append(category); form.append(categoryLabel); fields.category_id = category;
    field('stock', '库存数量', 'number'); field('accent', '视觉色彩'); field('badge', '标签');
    const activeLabel = document.createElement('label'); activeLabel.className = 'check'; const active = document.createElement('input'); active.type = 'checkbox'; active.name = 'active'; active.checked = product.active !== false; activeLabel.append(active, '在售'); form.append(activeLabel); fields.active = active;
    const submit = document.createElement('button'); submit.className = 'button'; submit.textContent = '保存'; form.append(submit);
    form.onsubmit = async event => { event.preventDefault(); const payload = { name: fields.name.value, description: fields.description.value, price_cents: Number(fields.price_cents.value || 0), delivery_type: fields.delivery_type.value, category_id: fields.category_id.value ? Number(fields.category_id.value) : null, stock: Number(fields.stock.value || 0), accent: fields.accent.value, badge: fields.badge.value, active: fields.active.checked }; try { await api(product.id ? `/api/admin/products/${product.id}` : '/api/admin/products', { method: product.id ? 'PUT' : 'POST', body: JSON.stringify(payload) }); $('#modal').close(); toast('商品已保存'); products(); } catch (error) { toast(error.message); } };
    $('#modalBody').replaceChildren(form); $('#modal').showModal();
  }

  async function toggleProduct(product) { try { if (product.active === false) await api(`/api/admin/products/${product.id}`, { method: 'PUT', body: JSON.stringify({ active: true }) }); else await api(`/api/admin/products/${product.id}`, { method: 'DELETE', body: '{}' }); toast(product.active === false ? '商品已恢复上架' : '商品已下架'); products(); } catch (error) { toast(error.message); } }

  function cardForm(product) { const form = document.createElement('form'); form.className = 'form'; const h = document.createElement('h2'); h.textContent = `导入卡密 · ${product.name}`; const textarea = document.createElement('textarea'); textarea.required = true; textarea.placeholder = '每行一条卡密'; const button = document.createElement('button'); button.className = 'button'; button.textContent = '导入'; form.append(h, textarea, button); form.onsubmit = async event => { event.preventDefault(); try { await api(`/api/admin/products/${product.id}/cards`, { method: 'POST', body: JSON.stringify({ codes: textarea.value.split(/\r?\n/).map(x => x.trim()).filter(Boolean) }) }); $('#modal').close(); toast('卡密导入成功'); } catch (error) { toast(error.message); } }; $('#modalBody').replaceChildren(form); $('#modal').showModal(); }

  async function categories() {
    const content = shell('分类管理', 'TAXONOMY'); const panel = document.createElement('div'); panel.className = 'panel'; const form = document.createElement('form'); form.className = 'filters'; const name = document.createElement('input'); name.placeholder = '分类名称'; name.required = true; const slug = document.createElement('input'); slug.placeholder = 'slug'; slug.required = true; const save = document.createElement('button'); save.className = 'button'; save.textContent = '新增分类'; form.append(name, slug, save); panel.append(form); const list = document.createElement('div'); panel.append(list); content.append(panel);
    async function load() { const data = await api('/api/admin/categories'); list.replaceChildren(table(['ID', '名称', 'Slug', '操作'], (data.items || []).map(item => [item.id, item.name, item.slug, (() => { const wrap = document.createElement('div'); wrap.className = 'actions'; wrap.append(actionButton('编辑', () => editCategory(item)), actionButton('删除', () => deleteCategory(item), 'ghost danger')); return wrap; })()] ))); }
    form.onsubmit = async event => { event.preventDefault(); try { await api('/api/admin/categories', { method: 'POST', body: JSON.stringify({ name: name.value, slug: slug.value }) }); name.value = ''; slug.value = ''; await load(); } catch (error) { toast(error.message); } };
    function editCategory(item) { const edit = document.createElement('form'); edit.className = 'form'; const h = document.createElement('h2'); h.textContent = '编辑分类'; const n = document.createElement('input'); n.value = item.name; n.required = true; const s = document.createElement('input'); s.value = item.slug; s.required = true; const b = document.createElement('button'); b.className = 'button'; b.textContent = '保存'; edit.append(h, n, s, b); edit.onsubmit = async event => { event.preventDefault(); try { await api(`/api/admin/categories/${item.id}`, { method: 'PUT', body: JSON.stringify({ name: n.value, slug: s.value }) }); $('#modal').close(); await load(); } catch (error) { toast(error.message); } }; $('#modalBody').replaceChildren(edit); $('#modal').showModal(); }
    async function deleteCategory(item) { if (!window.confirm(`删除分类“${item.name}”？`)) return; try { await api(`/api/admin/categories/${item.id}`, { method: 'DELETE', body: '{}' }); await load(); } catch (error) { toast(error.message); } }
    await load();
  }

  async function users() { const content = shell('用户列表', 'CUSTOMERS'); const panel = document.createElement('div'); panel.className = 'panel'; const data = await api('/api/admin/users'); panel.append(table(['ID', '邮箱', '角色', '注册时间'], (data.items || []).map(x => [x.id, x.email, x.role, x.created_at]))); content.append(panel); }

  async function settings() {
    const content = shell('设置与密钥', 'CONFIGURATION'); const data = await api('/api/admin/settings'); const panel = document.createElement('div'); panel.className = 'panel'; const title = document.createElement('h2'); title.textContent = '商店信息'; const form = document.createElement('form'); form.className = 'form'; const name = document.createElement('input'); name.name = 'name'; name.value = data.shop?.name || ''; const tagline = document.createElement('input'); tagline.name = 'tagline'; tagline.value = data.shop?.tagline || ''; const button = document.createElement('button'); button.className = 'button'; button.textContent = '保存商店信息'; form.append(name, tagline, button); form.onsubmit = async event => { event.preventDefault(); try { await api('/api/admin/settings', { method: 'PUT', body: JSON.stringify({ name: name.value, tagline: tagline.value }) }); toast('设置已保存'); } catch (error) { toast(error.message); } }; panel.append(title, form);
    (data.payments || []).forEach(payment => { const p = document.createElement('p'); p.textContent = `${payment.name}：${payment.enabled ? '已启用' : '未启用'}${payment.configured ? '' : ' · 缺少商户配置'}`; panel.append(p); });
    const mailTitle = document.createElement('h2'); mailTitle.textContent = '买家发货邮件';
    const mailInfo = document.createElement('p'); mailInfo.textContent = `${data.mail?.enabled ? '已启用' : '未启用'} · ${data.mail?.configured ? 'SMTP配置完整' : 'SMTP未配置或不合法'} · ${data.mail?.include_delivery ? '包含交付内容' : '仅通知，买家凭原密码查单'}`;
    const mailHelp = document.createElement('p'); mailHelp.className = 'notice'; mailHelp.textContent = '自动卡密与手工发货后异步通知下单邮箱；邮件失败不撤销发货。SMTP凭据只在服务器环境变量中设置，启用前请阅读 docs/EMAIL.md。SMTP接受不等于已进入收件箱。';
    panel.append(mailTitle, mailInfo, mailHelp, actionButton('查看发货邮件记录', showDeliveryEmails, 'button mint'));
    const keyTitle = document.createElement('h2'); keyTitle.textContent = 'API Keys'; panel.append(keyTitle); const keys = await api('/api/admin/api-keys'); panel.append(table(['名称', '前缀', '状态', '创建时间', '操作'], (keys.items || []).map(key => [key.name, key.prefix, key.active ? 'active' : 'revoked', key.created_at, key.active ? actionButton('撤销', async () => { try { await api(`/api/admin/api-keys/${key.id}`, { method: 'DELETE', body: '{}' }); toast('密钥已撤销'); settings(); } catch (error) { toast(error.message); } }, 'ghost danger') : '—'])));
    const keyForm = document.createElement('form'); keyForm.className = 'filters'; const input = document.createElement('input'); input.required = true; input.placeholder = '新 Key 名称'; const create = document.createElement('button'); create.className = 'button'; create.textContent = '生成密钥'; keyForm.append(input, create); keyForm.onsubmit = async event => { event.preventDefault(); try { const result = await api('/api/admin/api-keys', { method: 'POST', body: JSON.stringify({ name: input.value }) }); const output = document.createElement('div'); output.className = 'key-once'; output.textContent = `API Key（仅此显示）：${result.api_key}\nAPI Secret（仅此显示）：${result.api_secret}`; panel.append(output); input.value = ''; toast('请立即保存密钥'); } catch (error) { toast(error.message); } }; panel.append(keyForm); content.append(panel);
  }

  async function showDeliveryEmails() {
    const box = document.createElement('div'); const heading = document.createElement('h2'); heading.textContent = '发货邮件记录';
    const info = document.createElement('p'); info.className = 'notice'; const list = document.createElement('div');
    const states = {pending:'等待发送',sending:'发送中',sent:'SMTP已接受',failed:'最终失败'};
    async function load() {
      const data = await api('/api/admin/delivery-emails');
      info.textContent = `待发 ${data.counts.pending || 0} · 发送中 ${data.counts.sending || 0} · SMTP已接受 ${data.counts.sent || 0} · 失败 ${data.counts.failed || 0}。最近200条，每条实际交付对应一条通知。`;
      list.replaceChildren((data.items || []).length ? table(['订单号','商品','买家邮箱','状态','尝试次数','错误类别','操作'],data.items.map(item=>{
        let action = '—';
        if(item.status==='failed') { action=actionButton('重新入队',async()=>{try{await api(`/api/admin/delivery-emails/${item.id}/retry`,{method:'POST',body:'{}'});toast('已重新入队，不会重复发货');await load();}catch(error){toast(error.message);}}); action.disabled=!data.mail.enabled || !data.mail.configured; }
        return [item.order_no,item.product_name,item.email,states[item.status] || item.status,item.attempts,item.last_error || '—',action];
      })) : Object.assign(document.createElement('p'),{textContent:'暂无邮件任务。启用后，仅新的实际发货入队，不自动补发历史订单。'}));
    }
    box.append(heading,info,actionButton('刷新记录',()=>load().catch(error=>toast(error.message))),list);
    $('#modalBody').replaceChildren(box); $('#modal').showModal();
    try{await load();}catch(error){toast(error.message);}
  }

  const pages = { dashboard, orders, products, categories, settings, users };
  async function go(page) { state.page = page; $('#pageTitle').textContent = { dashboard: '概览 Overview', orders: '订单 Orders', products: '商品 Products', categories: '分类 Categories', settings: '设置 Settings', users: '用户 Users' }[page]; $$('.nav').forEach(button => button.classList.toggle('active', button.dataset.page === page)); try { await pages[page](); } catch (error) { toast(error.message); } }

  function showLogin() {
    const app = $('#app'); app.replaceChildren(); const box = document.createElement('div'); box.className = 'content'; const panel = document.createElement('div'); panel.className = 'panel'; const eyebrow = document.createElement('p'); eyebrow.className = 'eyebrow'; eyebrow.textContent = 'STARHARBOR OPS'; const heading = document.createElement('h1'); heading.textContent = '管理员登录'; const intro = document.createElement('p'); intro.textContent = '使用后台管理员邮箱和密码进入控制台。'; const form = document.createElement('form'); form.className = 'form'; const email = document.createElement('input'); email.type = 'email'; email.required = true; email.placeholder = '管理员邮箱'; const password = document.createElement('input'); password.type = 'password'; password.required = true; password.placeholder = '密码'; const button = document.createElement('button'); button.className = 'button'; button.textContent = '登录控制台'; form.append(email, password, button); form.onsubmit = async event => { event.preventDefault(); try { const result = await api('/api/auth/login', { method: 'POST', body: JSON.stringify({ email: email.value, password: password.value }) }); state.user = result.user; if (state.user?.role !== 'admin') throw new Error('该账号没有管理员权限'); $('#adminEmail').textContent = state.user.email; toast('登录成功'); addUsersNav(); go('dashboard'); } catch (error) { toast(error.message); } }; panel.append(eyebrow, heading, intro, form); box.append(panel); app.append(box); }

  function addUsersNav() { if ($('.nav[data-page="users"]')) return; const button = document.createElement('button'); button.className = 'nav'; button.dataset.page = 'users'; button.textContent = '用户 Users'; button.onclick = () => go('users'); $('.side-label').insertAdjacentElement('afterend', button); }

  $$('.nav[data-page]').forEach(button => button.onclick = () => go(button.dataset.page));
  $('[data-close]').onclick = () => $('#modal').close(); $('#mobileMenu').onclick = () => $('.side').classList.toggle('open');
  $('#logout').onclick = async () => { try { await api('/api/auth/logout', { method: 'POST', body: '{}' }); const boot = await api('/api/bootstrap'); state.csrf = boot.csrf_token; state.user = null; $('#adminEmail').textContent=''; showLogin(); } catch (error) { toast(error.message); } };

  (async () => {
    try {
      const boot = await api('/api/bootstrap'); state.csrf = boot.csrf_token || ''; state.user = boot.user; $('#adminEmail').textContent = state.user?.email || '';
      if (!state.user) { showLogin(); return; }
      if (state.user.role !== 'admin') { showLogin(); toast('需要管理员权限'); return; }
      addUsersNav(); go('dashboard');
    } catch (error) { showLogin(); toast(error.message); }
  })();
})();
