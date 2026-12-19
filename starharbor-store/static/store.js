(() => {
  'use strict';
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const CART_KEY = 'starharbor_cart_v1';
  const S = {csrf: '', user: null, categories: [], products: [], known: new Map(), cart: [], payments: [], busy: false, auth: 'login', category: '', loadSeq: 0};
  const money = cents => `¥${(Number(cents || 0) / 100).toFixed(2)}`;
  const statusName = key => ({pending:'等待付款',paid:'已付款 · 待发货',fulfilled:'已交付',expired:'已过期',cancelled:'已取消'}[key] || key);
  const isAuto = product => !!(product && (product.auto_delivery || product.delivery_type === 'auto'));
  const deliveryName = product => isAuto(product) ? '自动发卡' : '人工交付';
  const safeImage = value => typeof value === 'string' && /^\/uploads\/products\/[a-f0-9]{32}\.(jpg|png|webp|gif)$/.test(value) ? value : '';
  function picture(src, alt, size, eager = false) {
    const img = document.createElement('img'); img.src = src; img.alt = alt || ''; img.decoding = 'async';
    if (!eager) img.loading = 'lazy';
    img.width = size[0]; img.height = size[1]; img.className = 'pic';
    img.onerror = () => { const host = img.parentElement; img.remove(); if (host) host.classList.remove('has-pic'); };
    return img;
  }
  function artFill(box, product, glyphClass, size, eager) {
    const src = safeImage(product.image);
    if (src) { box.classList.add('has-pic'); box.append(picture(src, product.name, size, eager)); }
    const g = el('span', glyphClass, glyph(product.name)); g.setAttribute('aria-hidden', 'true'); box.prepend(g);
    return box;
  }
  const el = (tag, className, text) => { const node = document.createElement(tag); if (className) node.className = className; if (text !== undefined && text !== null) node.textContent = text; return node; };
  const glyph = name => (String(name || '星').trim()[0] || '星').toUpperCase();
  const accent = value => /^#[0-9a-fA-F]{6}$/.test(value || '') ? value : '#cfe9df';
  let toastTimer;
  function toast(text, kind = '') { const t = $('#toast'); t.textContent = text; t.className = 'show ' + kind; clearTimeout(toastTimer); toastTimer = setTimeout(() => t.className = '', 3200); }
  function btn(text, action, cls = 'button ghost') { const node = el('button', cls, text); node.type = 'button'; node.onclick = action; return node; }
  async function withBusy(button, task) { if (button) { button.setAttribute('aria-busy', 'true'); button.disabled = true; } try { return await task(); } finally { if (button) { button.removeAttribute('aria-busy'); button.disabled = false; } } }

  async function api(path, options = {}) {
    const method = options.method || 'GET'; const headers = {Accept: 'application/json', ...(options.headers || {})};
    if (method !== 'GET') { headers['Content-Type'] = 'application/json'; headers['X-CSRF-Token'] = S.csrf; }
    let response;
    try { response = await fetch(path, {...options, method, headers, credentials: 'same-origin'}); }
    catch (_) { throw Error('网络连接失败，请检查网络后重试'); }
    const data = await response.json().catch(() => ({ok: false, error: '服务器响应格式不正确'}));
    if (!response.ok || data.ok === false) throw Error(data.error || '请求失败');
    return data;
  }
  const post = (path, data, token) => api(path, {method: 'POST', body: JSON.stringify(data), headers: token ? {'X-Order-Token': token} : {}});
  const openDialog = id => { const d = $(id); if (!d.open) d.showModal(); };
  const savedOrder = () => ({no: sessionStorage.getItem('starharbor_order_no'), token: sessionStorage.getItem('starharbor_order_token'), fingerprint: sessionStorage.getItem('starharbor_order_cart')});
  function saveOrder(no, token) { sessionStorage.setItem('starharbor_order_no', no); if (token) sessionStorage.setItem('starharbor_order_token', token); }

  /* ---------- bootstrap & account ---------- */
  async function refreshBootstrap() {
    const data = await api('/api/bootstrap'); S.csrf = data.csrf_token; S.user = data.user; S.payments = data.payments || [];
    if (data.shop?.name) { const short = data.shop.name.replace(/\s*STARHARBOR\s*/i, ' ').trim(); $('.brand-text b').textContent = short || data.shop.name; $('.brand-text small').hidden = !/STARHARBOR/i.test(data.shop.name); }
    if (data.shop?.tagline) $('.hero-lede').textContent = data.shop.tagline;
    const link = $('#accountLink');
    link.classList.toggle('signed-in', !!S.user);
    $('.account-label', link).textContent = S.user ? S.user.email.split('@')[0] + ' · 退出' : '登录 / 注册';
    link.title = S.user ? `${S.user.email}（点击退出）` : '登录或注册';
    $$('.wallet-nav').forEach(node => node.classList.toggle('wallet-hidden', !S.user));
    $('#accountHint').textContent = S.user ? `已登录 ${S.user.email}，以下是你的购买记录。` : '登录后可集中查看购买记录；游客订单请用上方查单。';
    $('#accountOrders').replaceChildren();
    if (S.user) await loadOrders(); else $('#accountOrders').append(emptyState('◎', '尚未登录', '登录后自动同步你的订单与钱包。', '登录 / 注册', () => openDialog('#authDialog')));
    window.dispatchEvent(new CustomEvent('starharbor:bootstrap-refresh', {detail: data}));
  }

  function emptyState(icon, title, text, actionText, action) {
    const box = el('div', 'empty'); box.append(el('div', 'empty-icon', icon), el('h3', '', title), el('p', '', text));
    if (actionText) box.append(btn(actionText, action, 'button dark small'));
    return box;
  }

  /* ---------- catalog ---------- */
  function renderCategories() {
    const pills = $('#categoryPills'); pills.replaceChildren();
    const make = (label, id) => { const b = btn(label, () => selectCategory(id), ''); b.setAttribute('role', 'tab'); b.dataset.id = id; b.setAttribute('aria-selected', String(S.category === id)); return b; };
    pills.append(make('全部', ''));
    S.categories.forEach(category => pills.append(make(category.name, String(category.id))));
  }
  function selectCategory(id) {
    S.category = id; $$('#categoryPills button').forEach(node => node.setAttribute('aria-selected', String(node.dataset.id === id)));
    loadProducts().catch(error => toast(error.message, 'error'));
  }
  function skeletons(grid, count = 6) {
    grid.replaceChildren();
    for (let i = 0; i < count; i++) { const card = el('div', 'product-card skeleton'); const body = el('div', 'product-body'); body.append(el('div', 'sk-line'), el('div', 'sk-line'), el('div', 'sk-line short')); card.append(el('div', 'product-art'), body); grid.append(card); }
  }
  async function loadProducts() {
    const seq = ++S.loadSeq; const grid = $('#productGrid'); grid.setAttribute('aria-busy', 'true');
    if (!grid.children.length || grid.querySelector('.empty')) skeletons(grid);
    const q = $('#searchInput').value.trim();
    const query = new URLSearchParams({q, category: S.category});
    try {
      const data = await api('/api/products?' + query);
      if (seq !== S.loadSeq) return;
      S.products = data.items || []; S.products.forEach(p => S.known.set(p.id, p));
      grid.replaceChildren();
      $('#resultCount').textContent = S.products.length ? `共 ${S.products.length} 件` : '';
      if (!S.products.length) {
        const filtered = q || S.category;
        grid.append(filtered ? emptyState('⌕', '没有找到匹配的商品', '换个关键词，或查看全部商品。', '清除筛选', () => { $('#searchInput').value = ''; $('#searchClear').hidden = true; selectCategory(''); })
          : emptyState('✦', '商品即将上架', '管理员可在后台添加商品与库存。'));
      }
      S.products.forEach(product => grid.append(productCard(product)));
    } catch (error) {
      if (seq !== S.loadSeq) return;
      grid.replaceChildren(emptyState('!', '商品加载失败', error.message, '重新加载', () => loadProducts().catch(e => toast(e.message, 'error'))));
    } finally { if (seq === S.loadSeq) grid.setAttribute('aria-busy', 'false'); }
  }
  function productCard(product) {
    const soldOut = product.stock <= 0;
    const card = el('article', 'product-card' + (soldOut ? ' soldout' : ''));
    card.style.setProperty('--accent', accent(product.accent));
    const art = artFill(el('div', 'product-art'), product, 'product-glyph', [400, 400]);
    const body = el('div', 'product-body');
    const top = el('div', 'product-top');
    top.append(el('span', 'chip ' + (isAuto(product) ? 'mint' : ''), product.badge || deliveryName(product)));
    top.append(el('span', 'chip ' + (soldOut ? 'danger' : 'muted'), soldOut ? '已售罄' : `库存 ${product.stock}`));
    const foot = el('div', 'product-foot');
    const price = el('span', 'price' + (product.price_cents === 0 ? ' free' : ''), product.price_cents === 0 ? '免费' : money(product.price_cents));
    const add = el('button', 'add-btn', '+'); add.type = 'button'; add.disabled = soldOut; add.setAttribute('aria-label', `加入购物车：${product.name}`);
    add.onclick = event => { event.stopPropagation(); addCart(product); };
    foot.append(price, add);
    body.append(top, el('h3', '', product.name), el('p', '', product.summary || product.description || ''), foot);
    card.append(art, body);
    card.tabIndex = 0; card.setAttribute('role', 'button'); card.setAttribute('aria-label', '查看商品：' + product.name);
    card.onclick = () => showProduct(product.id);
    card.onkeydown = event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); showProduct(product.id); } };
    return card;
  }
  /* Description HTML is cleaned on the server; this is a second, lightweight whitelist before insertion. */
  const RICH_TAGS = new Set(['P','BR','STRONG','B','EM','I','U','S','UL','OL','LI','H2','H3','H4','BLOCKQUOTE','A','IMG','TABLE','THEAD','TBODY','TR','TD','TH','HR','SPAN','CODE','PRE']);
  const RICH_ATTRS = {A: ['href','title','rel','target'], IMG: ['src','alt','width','height','loading','decoding'], TD: ['colspan','rowspan'], TH: ['colspan','rowspan'], OL: ['start']};
  function richNode(html) {
    const box = el('div', 'detail-desc rich');
    const doc = new DOMParser().parseFromString('<body>' + String(html || ''), 'text/html');
    const copy = (src, dst) => { src.childNodes.forEach(node => {
      if (node.nodeType === 3) { dst.append(document.createTextNode(node.textContent)); return; }
      if (node.nodeType !== 1) return;
      if (!RICH_TAGS.has(node.tagName)) { if (!['SCRIPT','STYLE','IFRAME','OBJECT','EMBED','TEMPLATE','SVG','MATH'].includes(node.tagName)) copy(node, dst); return; }
      const out = document.createElement(node.tagName.toLowerCase());
      for (const name of RICH_ATTRS[node.tagName] || []) { const v = node.getAttribute(name); if (v != null) out.setAttribute(name, v); }
      if (node.tagName === 'A') { if (!/^https?:\/\//i.test(out.getAttribute('href') || '')) { copy(node, dst); return; } out.rel = 'nofollow noopener noreferrer'; out.target = '_blank'; }
      if (node.tagName === 'IMG' && !/^\/uploads\/products\/[a-f0-9]{32}\.(jpg|png|webp|gif)$/.test(out.getAttribute('src') || '')) return;
      if (node.tagName === 'TABLE') { const wrap = el('div', 'rich-table'); wrap.append(out); copy(node, out); dst.append(wrap); return; }
      copy(node, out); dst.append(out);
    }); };
    copy(doc.body, box);
    return box;
  }
  async function showProduct(id) {
    const box = $('#productDetail'); box.replaceChildren(el('div', 'detail-art'), el('p', 'form-hint', '正在加载商品…')); openDialog('#productDialog');
    try {
      const {product} = await api('/api/products/' + encodeURIComponent(id)); S.known.set(product.id, product);
      box.replaceChildren();
      const art = artFill(el('div', 'detail-art'), product, 'detail-glyph', [1200, 675], true); art.style.setProperty('--accent', accent(product.accent));
      const chips = el('div', 'product-top'); chips.append(el('span', 'chip ' + (isAuto(product) ? 'mint' : ''), deliveryName(product)));
      if (product.badge) chips.append(el('span', 'chip', product.badge));
      const title = el('h2', '', product.name); title.id = 'productDetailTitle';
      const priceRow = el('div', 'detail-price'); priceRow.append(el('span', 'price' + (product.price_cents === 0 ? ' free' : ''), product.price_cents === 0 ? '免费' : money(product.price_cents)), el('span', 'chip ' + (product.stock > 0 ? 'muted' : 'danger'), product.stock > 0 ? `库存 ${product.stock}` : '已售罄'));
      const facts = el('div', 'detail-facts');
      const fact = (label, value) => { const d = el('div'); d.append(el('b', '', value), document.createTextNode(label)); return d; };
      facts.append(fact('交付方式', isAuto(product) ? '付款后自动发卡' : '付款后人工处理'), fact('订单查询', '邮箱 + 查单密码'));
      const link = el('a', 'detail-link', '商品详情页 / 分享链接'); link.href = '/products/' + encodeURIComponent(product.slug || product.id);
      let qty = 1; const max = Math.max(0, Math.min(product.stock, 100));
      const stepper = el('div', 'stepper'); const out = el('output', '', '1');
      const minus = btn('−', () => { qty = Math.max(1, qty - 1); sync(); }, ''); const plus = btn('+', () => { qty = Math.min(max, qty + 1); sync(); }, '');
      minus.setAttribute('aria-label', '减少数量'); plus.setAttribute('aria-label', '增加数量'); stepper.append(minus, out, plus);
      const sync = () => { out.textContent = qty; minus.disabled = qty <= 1; plus.disabled = qty >= max; };
      const add = btn(product.stock ? '加入购物车' : '已售罄', () => { addCart(product, qty); $('#productDialog').close(); }, 'button ghost');
      const buy = btn('立即购买', () => { addCart(product, qty, true); $('#productDialog').close(); openCheckout(); }, 'button primary');
      add.disabled = buy.disabled = !product.stock; if (!product.stock) { minus.disabled = plus.disabled = true; }
      const bar = el('div', 'detail-buy'); bar.append(stepper, add, buy);
      const desc = product.description_html ? richNode(product.description_html) : el('p', 'detail-desc', product.description || '暂无介绍');
      box.append(art, chips, title, priceRow, desc, facts, link, bar); sync();
    } catch (error) { $('#productDialog').close(); toast(error.message, 'error'); }
  }

  /* ---------- cart (persisted) ---------- */
  function persistCart() { try { localStorage.setItem(CART_KEY, JSON.stringify(S.cart.map(({product_id, quantity}) => ({product_id, quantity})))); } catch (_) {} }
  function restoreCart() {
    try { const raw = JSON.parse(localStorage.getItem(CART_KEY) || '[]'); if (Array.isArray(raw)) S.cart = raw.filter(x => Number.isInteger(x.product_id) && Number.isInteger(x.quantity) && x.quantity > 0).map(x => ({...x, name: '…', price_cents: 0, stock: x.quantity})); } catch (_) { S.cart = []; }
  }
  async function reconcileCart() {
    if (!S.cart.length) return;
    const all = (await api('/api/products')).items || []; all.forEach(p => S.known.set(p.id, p));
    const before = S.cart.length; let clamped = false;
    S.cart = S.cart.filter(item => { const p = S.known.get(item.product_id); if (!p || p.stock <= 0) return false; if (item.quantity > p.stock) { item.quantity = p.stock; clamped = true; } Object.assign(item, {name: p.name, price_cents: p.price_cents, stock: p.stock, accent: p.accent, image: p.image}); return true; });
    if (S.cart.length < before || clamped) toast('购物车已按最新库存与价格更新');
    renderCart();
  }
  function addCart(product, quantity = 1, quiet = false) {
    const old = S.cart.find(item => item.product_id === product.id);
    const want = (old ? old.quantity : 0) + quantity;
    if (want > product.stock) { toast('超过可售库存', 'error'); return; }
    if (old) Object.assign(old, {quantity: want, price_cents: product.price_cents, stock: product.stock, image: product.image});
    else S.cart.push({product_id: product.id, name: product.name, price_cents: product.price_cents, quantity, stock: product.stock, accent: product.accent, image: product.image});
    renderCart(); if (!quiet) toast(`已加入购物车 · ${product.name}`);
  }
  const cartTotal = () => S.cart.reduce((sum, item) => sum + item.price_cents * item.quantity, 0);
  function clearPurchasedCart() { S.cart = []; renderCart(); sessionStorage.removeItem('starharbor_order_cart'); }
  function renderCart() {
    const list = $('#cartItems'); list.replaceChildren();
    S.cart.forEach((item, index) => {
      const row = el('div', 'cart-line');
      const thumb = artFill(el('div', 'cart-thumb'), item, 'thumb-glyph', [96, 96]); thumb.style.setProperty('--accent', accent(item.accent));
      const info = el('div'); info.append(el('p', '', item.name), el('small', '', `${money(item.price_cents)} × ${item.quantity}`));
      const remove = btn('移除', () => { S.cart.splice(index, 1); renderCart(); }, 'remove'); info.append(document.createElement('br'), remove);
      const stepper = el('div', 'stepper'); const minus = btn('−', () => { if (item.quantity > 1) item.quantity--; else S.cart.splice(index, 1); renderCart(); }, ''); const plus = btn('+', () => { if (item.quantity < item.stock) { item.quantity++; renderCart(); } else toast('超过可售库存', 'error'); }, '');
      minus.setAttribute('aria-label', '减少'); plus.setAttribute('aria-label', '增加'); stepper.append(minus, el('output', '', String(item.quantity)), plus);
      row.append(thumb, info, stepper); list.append(row);
    });
    if (!S.cart.length) list.append(emptyState('＋', '购物车是空的', '挑几件好物再来结账吧。', '去逛逛', () => { closeCart(); location.hash = 'catalog'; }));
    const count = S.cart.reduce((sum, item) => sum + item.quantity, 0);
    $('#cartCount').textContent = count; $('#tabCartCount').textContent = count; $('#tabCartCount').hidden = !count;
    $('#cartTotal').textContent = money(cartTotal()); $('#checkoutOpen').disabled = !S.cart.length;
    persistCart();
  }
  function openCart() { $('#cartDrawer').classList.add('open'); $('#cartDrawer').setAttribute('aria-hidden', 'false'); $('#scrim').classList.add('show'); setTimeout(() => $('#cartClose').focus(), 50); }
  function closeCart() { $('#cartDrawer').classList.remove('open'); $('#cartDrawer').setAttribute('aria-hidden', 'true'); $('#scrim').classList.remove('show'); }

  /* ---------- orders ---------- */
  async function loadOrders() {
    const list = $('#accountOrders');
    try {
      const {items} = await api('/api/orders'); list.replaceChildren();
      (items || []).forEach(order => {
        const row = el('button', 'order-row'); row.type = 'button';
        const amount = el('span', 'amount'); amount.append(el('span', '', money(order.total_cents)), el('span', 'status-pill status-' + order.status, statusName(order.status)));
        row.append(el('span', 'no', order.order_no), amount, el('span', 'meta', `${(order.items || []).map(i => i.name).join('、') || order.notes || '订单'} · ${String(order.created_at).slice(0, 16).replace('T', ' ')}`));
        row.onclick = () => showOrder(order.order_no, $('#lookupResult'));
        list.append(row);
      });
      if (!items?.length) list.append(emptyState('≡', '暂时还没有订单', '下单后会出现在这里。', '去逛逛', () => location.hash = 'catalog'));
    } catch (error) { list.replaceChildren(emptyState('!', '订单加载失败', error.message)); }
  }
  const PAY_ICON = {wallet: '余', alipay: '支', wechat: '微', wxpay: '微', paypal: 'P', bepusdt: '₮', usdt: '₮', qqpay: 'Q', bank: '银', jdpay: '京', free: '0'};
  function payOption(id, name, hint, checked, disabled) {
    const method = id.startsWith('epay_') ? id.slice(5) : id;
    const label = el('label', 'pay-option' + (disabled ? ' disabled' : ''));
    const radio = document.createElement('input'); radio.type = 'radio'; radio.name = 'provider'; radio.value = id; radio.checked = checked; radio.disabled = disabled;
    const icon = el('span', 'pay-icon pay-' + method, PAY_ICON[method] || '¥');
    const text = el('span', 'pay-name', name); if (hint) text.append(el('small', '', hint));
    label.append(radio, icon, text); return label;
  }
  function paymentChoices(box, total, {allowWallet = true} = {}) {
    box.replaceChildren(); let checked = false;
    if (total === 0) { box.append(payOption('free', '零元结账', '无需付款', true, false)); return; }
    if (S.user && allowWallet) { box.append(payOption('wallet', '余额支付', '使用钱包余额', true, false)); checked = true; }
    const enabled = S.payments.filter(p => p.enabled);
    enabled.forEach(p => { const epay = p.id.startsWith('epay_'); const name = epay ? p.name.replace(/^易支付\s*·\s*/, '') : (p.id === 'bepusdt' ? 'USDT' : p.name); box.append(payOption(p.id, name, epay ? '易支付通道' : (p.id === 'paypal' ? '按汇率折算美元' : (p.id === 'bepusdt' ? 'TRC20 网络' : '')), !checked, false)); checked = true; });
    if (!checked) box.append(el('p', 'notice warn', S.user ? '商户暂未启用在线支付，可先创建订单，或使用余额支付。' : '商户暂未启用在线支付。可先创建待付款订单（15 分钟内保留库存），或登录后使用余额支付。'));
  }
  function kv(pairs) { const dl = el('dl', 'kv'); pairs.forEach(([k, v]) => { if (v === undefined || v === null || v === '') return; dl.append(el('dt', '', k), el('dd', '', v)); }); return dl; }
  function renderOrder(box, order, token, controls = true) {
    box.replaceChildren(); const card = el('div', 'order-card'); box.append(card);
    const head = el('div', 'order-head'); head.append(el('h3', '', order.order_no), el('span', 'status-pill status-' + order.status, statusName(order.status)));
    card.append(head, kv([['金额', money(order.total_cents)], ['邮箱', order.email], ['创建时间', String(order.created_at || '').slice(0, 19).replace('T', ' ')], ['备注', order.notes]]));
    if ((order.items || []).length) { const ul = el('ul', 'line-items'); order.items.forEach(item => { const li = el('li'); li.append(el('span', '', `${item.name} × ${item.quantity}`), el('span', '', money(item.unit_cents * item.quantity))); ul.append(li); }); card.append(ul); }
    (order.deliveries || []).forEach(delivery => {
      const section = el('section', 'delivery-record'); section.append(el('strong', '', `交付内容 · ${delivery.product_name}`), el('pre', '', delivery.content));
      section.append(btn('复制交付内容', async () => { try { await navigator.clipboard.writeText(delivery.content); toast('交付内容已复制'); } catch (_) { toast('请长按选中文字复制'); } }, 'button small'));
      card.append(section);
    });
    if (order.status === 'paid') card.append(el('p', 'notice', '付款已确认，正在为你发货，稍后刷新即可看到交付内容。'));
    if (order.status === 'pending') card.append(el('p', 'notice warn', '请保存订单号；游客可用下单邮箱与查单密码再次查询。未付款订单 15 分钟后自动取消。'));
    const actions = el('div', 'order-actions');
    if (controls && order.status === 'pending') {
      const isTopup = !(order.items || []).length;
      const fs = el('fieldset', 'payment-fieldset'); fs.append(el('legend', '', '选择支付方式')); const choices = el('div', 'payment-options'); fs.append(choices); paymentChoices(choices, order.total_cents, {allowWallet: !isTopup}); card.append(fs);
      const paymentResult = el('div');
      const payBtn = btn('继续付款', () => withBusy(payBtn, async () => {
        const provider = $('input[name="provider"]:checked', choices)?.value;
        if (!provider) return toast('暂时没有可用的支付方式', 'error');
        try { await pay(order.order_no, token, provider, paymentResult); } catch (error) { toast(error.message, 'error'); }
      }), 'button primary');
      const cancel = btn('取消订单', async () => {
        if (!window.confirm('取消此订单并释放库存？')) return;
        try { const result = await post('/api/orders/' + encodeURIComponent(order.order_no) + '/cancel', {}, token); renderOrder(box, result.order, token); sessionStorage.removeItem('starharbor_order_cart'); toast('订单已取消，库存已释放'); } catch (error) { toast(error.message, 'error'); }
      }, 'button danger');
      actions.append(payBtn, cancel); card.append(actions, paymentResult);
    }
    const refresh = btn('刷新订单', () => withBusy(refresh, () => showOrder(order.order_no, box, token)), 'button ghost');
    const extra = el('div', 'order-actions'); extra.append(refresh); card.append(extra);
  }
  async function showOrder(no, box = $('#lookupResult'), token = null) {
    try {
      const saved = savedOrder(); token = token || (saved.no === no ? saved.token : null);
      const data = await api('/api/orders/' + encodeURIComponent(no), {headers: token ? {'X-Order-Token': token} : {}}); renderOrder(box, data.order, token);
      if (box === $('#lookupResult')) box.scrollIntoView({behavior: 'smooth', block: 'start'});
    } catch (error) { toast(error.message, 'error'); }
  }
  async function pay(no, token, provider, box) {
    if (provider === 'wallet') {
      const result = await post('/api/orders/' + encodeURIComponent(no) + '/wallet-pay', {});
      if (result.order) { const target = box.closest('.result') || box; renderOrder(target, result.order, token, false); clearPurchasedCart(); closeCart(); toast('余额支付成功'); await loadProducts(); await refreshBootstrap(); }
      return;
    }
    const result = await post('/api/orders/' + encodeURIComponent(no) + '/checkout', {provider}, token); const checkout = result.checkout || {};
    box.replaceChildren();
    if (result.order && ['paid', 'fulfilled'].includes(result.order.status)) { renderOrder(box.closest('.result') || box, result.order, token, false); clearPurchasedCart(); await loadProducts(); return; }
    if (checkout.url) { box.append(el('p', 'notice', '正在前往支付页面…')); location.assign(checkout.url); return; }
    if (checkout.qr_text) {
      const qr = el('div', 'qr-box'); qr.append(el('strong', '', '请用对应 App 扫码付款'), el('p', 'form-hint', '付款完成后点「刷新订单」查看结果。'));
      const response = await fetch(`/api/orders/${encodeURIComponent(no)}/qr?provider=${encodeURIComponent(provider)}`, {headers: {'X-Order-Token': token || ''}, credentials: 'same-origin'});
      if (response.ok) { const svg = await response.text(); const image = el('img'); image.src = 'data:image/svg+xml;base64,' + btoa(svg); image.alt = '订单支付二维码'; image.width = 220; image.height = 220; qr.append(image); }
      qr.append(el('p', 'qr-text', checkout.qr_text), btn('复制支付链接', async () => { try { await navigator.clipboard.writeText(checkout.qr_text); toast('已复制'); } catch (_) { toast('请手动选择支付链接复制'); } }, 'button ghost small'));
      box.append(qr);
    }
  }
  window.StarharborPay = {showOrder: (no, token) => { saveOrder(no, token); return showOrder(no, $('#lookupResult'), token); }, toast};

  /* ---------- checkout ---------- */
  function openCheckout() {
    if (!S.cart.length) return toast('购物车还是空的', 'error');
    const summary = $('#checkoutSummary'); summary.replaceChildren(); const ul = el('ul', 'line-items');
    S.cart.forEach(item => { const li = el('li', 'with-thumb'); const name = el('span', 'line-name'); name.append(artFill(el('span', 'line-thumb'), item, 'thumb-glyph', [72, 72]), el('span', '', `${item.name} × ${item.quantity}`)); name.querySelector('.line-thumb').style.setProperty('--accent', accent(item.accent)); li.append(name, el('span', '', money(item.price_cents * item.quantity))); ul.append(li); });
    const total = el('div', 'summary-total'); total.append(el('span', '', '合计'), el('span', '', money(cartTotal()))); summary.append(ul, total);
    paymentChoices($('#paymentOptions'), cartTotal()); $('#checkoutResult').replaceChildren();
    const lookup = $('#checkoutForm [name="lookup_password"]');
    lookup.required = !S.user; $('#lookupField span').textContent = S.user ? '查单密码（可选，已登录可在“我的订单”查看）' : '查单密码';
    if (S.user) $('#checkoutForm [name="email"]').value = S.user.email;
    $$('.steps li').forEach((li, i) => li.className = i === 0 ? 'done' : (i === 1 ? 'current' : ''));
    closeCart(); openDialog('#checkoutDialog');
  }
  $('#checkoutForm').onsubmit = async event => {
    event.preventDefault(); if (S.busy) return; S.busy = true;
    const submit = $('#checkoutSubmit'); const form = new FormData(event.currentTarget); const box = $('#checkoutResult');
    await withBusy(submit, async () => {
      try {
        const payload = {items: S.cart.map(item => ({product_id: item.product_id, quantity: item.quantity})), email: form.get('email'), lookup_password: form.get('lookup_password') || '', notes: form.get('notes')};
        const fingerprint = JSON.stringify({items: payload.items, email: payload.email, notes: payload.notes}); const saved = savedOrder();
        let no = saved.fingerprint === fingerprint ? saved.no : null; let token = saved.fingerprint === fingerprint ? saved.token : null; let order;
        if (no) { try { const result = await api('/api/orders/' + encodeURIComponent(no), {headers: token ? {'X-Order-Token': token} : {}}); if (result.order.status !== 'pending') no = null; else order = result.order; } catch (_) { no = null; } }
        if (!no) { const created = await post('/api/orders', payload); order = created.order; no = order.order_no; token = created.order_token; saveOrder(no, token); sessionStorage.setItem('starharbor_order_cart', fingerprint); }
        $$('.steps li').forEach((li, i) => li.className = i < 2 ? 'done' : 'current');
        renderOrder(box, order, token, false); const provider = form.get('provider');
        const payBox = el('div'); box.append(payBox);
        if (provider) { await pay(no, token, provider, payBox); if (provider === 'free') { clearPurchasedCart(); await loadProducts(); } }
        else toast('待付款订单已创建，请保存订单号');
        box.scrollIntoView({behavior: 'smooth', block: 'start'});
      } catch (error) { toast(error.message, 'error'); }
    });
    S.busy = false;
  };

  /* ---------- wiring ---------- */
  $('#searchInput').oninput = () => { $('#searchClear').hidden = !$('#searchInput').value; clearTimeout(S.searchTimer); S.searchTimer = setTimeout(() => loadProducts().catch(error => toast(error.message, 'error')), 260); };
  $('#searchClear').onclick = () => { $('#searchInput').value = ''; $('#searchClear').hidden = true; $('#searchInput').focus(); loadProducts().catch(() => {}); };
  $('#cartOpen').onclick = openCart; $('#tabCart').onclick = openCart;
  $('#cartClose').onclick = closeCart; $('#scrim').onclick = closeCart;
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && $('#cartDrawer').classList.contains('open')) closeCart(); });
  $$('[data-close]').forEach(node => node.onclick = () => node.closest('dialog').close());
  $$('dialog').forEach(dialog => dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); }));
  $('#checkoutOpen').onclick = openCheckout;
  $('#lookupForm').onsubmit = async event => {
    event.preventDefault(); const button = $('button[type=submit]', event.currentTarget);
    await withBusy(button, async () => { try {
      const result = await post('/api/orders/lookup', Object.fromEntries(new FormData(event.currentTarget)));
      const box = $('#lookupResult'); const list = result.orders || [{order: result.order, order_token: result.order_token}];
      if (list.length === 1) { saveOrder(list[0].order.order_no, list[0].order_token); renderOrder(box, list[0].order, list[0].order_token); return; }
      box.replaceChildren(); const wrap = el('div', 'orders-list'); box.append(el('p', 'notice', `找到 ${list.length} 个订单，点开查看详情`), wrap);
      list.forEach(({order, order_token}) => { const row = el('button', 'order-row'); row.type = 'button';
        row.append(el('span', 'no', order.order_no), el('span', 'status-pill status-' + order.status, statusName(order.status)), el('span', 'meta', `${(order.items || []).map(i => i.name).join('、') || order.notes || '订单'} · ${String(order.created_at).slice(0, 16).replace('T', ' ')}`));
        row.onclick = () => { saveOrder(order.order_no, order_token); renderOrder(box, order, order_token); box.scrollIntoView({behavior: 'smooth', block: 'start'}); };
        wrap.append(row); });
    } catch (error) { toast(error.message, 'error'); } });
  };
  $$('#authDialog [data-auth]').forEach(button => button.onclick = () => {
    S.auth = button.dataset.auth; $$('#authDialog [data-auth]').forEach(item => { item.classList.toggle('active', item === button); item.setAttribute('aria-selected', String(item === button)); });
    $('#authTitle').textContent = S.auth === 'login' ? '欢迎回来' : '建立你的星屿档案';
    $('#authHint').textContent = S.auth === 'login' ? '登录后可查看全部订单并使用余额支付。' : '注册后订单自动归档，可充值钱包。';
    $('#authForm [name=password]').autocomplete = S.auth === 'login' ? 'current-password' : 'new-password';
  });
  $('#accountLink').onclick = async event => {
    event.preventDefault(); if (!S.user) return openDialog('#authDialog');
    if (!window.confirm('退出当前账号？')) return;
    try { await post('/api/auth/logout', {}); await refreshBootstrap(); toast('已安全退出'); } catch (error) { toast(error.message, 'error'); }
  };
  $('#tabAccount').onclick = event => { if (!S.user) { event.preventDefault(); openDialog('#authDialog'); } };
  $('#authForm').onsubmit = async event => {
    event.preventDefault(); const button = $('button[type=submit]', event.currentTarget);
    await withBusy(button, async () => { try { await post('/api/auth/' + S.auth, Object.fromEntries(new FormData(event.currentTarget))); await refreshBootstrap(); $('#authDialog').close(); toast(S.auth === 'login' ? '登录成功' : '注册成功'); } catch (error) { toast(error.message, 'error'); } });
  };
  // highlight the tab for the section in view & mark sticky tools
  const tabs = $$('.tabbar [data-tab]');
  if ('IntersectionObserver' in window) {
    const seen = new IntersectionObserver(entries => entries.forEach(entry => { if (entry.isIntersecting) tabs.forEach(t => t.classList.toggle('active', t.dataset.tab === entry.target.id)); }), {rootMargin: '-45% 0px -50% 0px'});
    ['catalog', 'lookup', 'account'].forEach(id => $('#' + id) && seen.observe($('#' + id)));
    const sentinel = el('div'); $('#catalog').prepend(sentinel);
    new IntersectionObserver(([entry]) => $('.catalog-tools').classList.toggle('stuck', !entry.isIntersecting), {rootMargin: `-${parseInt(getComputedStyle(document.documentElement).getPropertyValue('--header')) || 60}px 0px 0px 0px`}).observe(sentinel);
  }

  async function init() {
    restoreCart(); renderCart(); skeletons($('#productGrid'));
    try {
      await refreshBootstrap();
      S.categories = (await api('/api/categories')).items || []; renderCategories();
      await loadProducts(); await reconcileCart();
      const params = new URLSearchParams(location.search); const saved = savedOrder();
      if (params.get('payment_no') && params.get('token')) {
        await post('/api/payments/paypal/return', {payment_no: params.get('payment_no'), token: params.get('token')}, saved.token);
        toast('PayPal 付款已确认'); if (saved.no) await showOrder(saved.no); history.replaceState(null, '', '/');
      } else if (params.get('payment_no') && saved.no) { await showOrder(saved.no); history.replaceState(null, '', '/'); }
      if (params.get('product') && /^\d+$/.test(params.get('product'))) await showProduct(params.get('product'));
      if (params.get('payment_cancelled')) toast('支付已取消，可从查单入口继续付款');
    } catch (error) { toast(error.message, 'error'); }
  }
  init();
})();
